"""Tests for the logo search of an MCP server; the network, the home folder and ``sips`` are fakes."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import os
import plistlib
import shutil
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from .. import server_icons
from ..server_icons import IconSubject, find_icon

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 24
JPEG = b"\xff\xd8\xff" + b"\0" * 24
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
PUBLIC_IP = "93.184.216.34"
SECRET = "sk-live-private-value"


def _url_of(data: bytes, kind: str = "image/png") -> str:
    """Return the data URL that the app shows for a file.

    Args:
        data: The file.
        kind: The MIME type.

    Returns:
        The data URL.
    """
    return f"data:{kind};base64,{base64.b64encode(data).decode()}"


class SlowBody(httpx.SyncByteStream, httpx.AsyncByteStream):
    """Send one byte at a time, each well inside the read timeout."""

    def __iter__(self) -> Iterator[bytes]:
        """Drip for a sync client.

        Yields:
            One byte.
        """
        for _ in range(30):
            time.sleep(0.1)
            yield b"x"

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Drip for an async client.

        Yields:
            One byte.
        """
        for _ in range(30):
            await asyncio.sleep(0.1)
            yield b"x"


class FakeWeb:
    """Public sites in memory: DNS answers, pages, and a record of what left this Mac."""

    def __init__(self) -> None:
        """Start with no pages; each unknown name resolves to a public address."""
        self.pages: dict[str, httpx.Response | bytes] = {}
        self.addresses: dict[str, str] = {}
        self.lookups: list[str] = []
        self.requests: list[httpx.Request] = []
        self.offline = False
        self.no_dns = False
        self.header_delay = 0.0
        self.lookup_delay = 0.0

    @property
    def urls(self) -> list[str]:
        """Return the requested addresses.

        Returns:
            The addresses in order.
        """
        return [str(request.url) for request in self.requests]

    def getaddrinfo(self, host: str, *_args: Any, **_kwargs: Any) -> list[Any]:
        """Answer one DNS lookup.

        Args:
            host: The name.

        Returns:
            One address, in the form of ``socket.getaddrinfo``.
        """
        self.lookups.append(host)
        time.sleep(self.lookup_delay)
        if self.no_dns:
            raise socket.gaierror(8, "nodename nor servname provided")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (self.addresses.get(host, PUBLIC_IP), 443))]

    def answer(self, request: httpx.Request) -> httpx.Response:
        """Answer one request; an unknown address is a 404.

        Args:
            request: The request.

        Returns:
            The response.
        """
        self.requests.append(request)
        if self.offline:
            raise httpx.ConnectError("offline")
        page = self.pages.get(str(request.url), httpx.Response(404))
        if isinstance(page, bytes):
            page = httpx.Response(200, content=page)
        # A response with a body in memory counts as read, so each answer is a new one.
        return httpx.Response(page.status_code, headers=page.headers, stream=page.stream)

    def transport(self, _url: str, _address: str) -> httpx.BaseTransport:
        """Stand in for the pinned transport.

        Returns:
            A transport that serves both kinds of client.
        """
        web = self

        class Transport(httpx.BaseTransport, httpx.AsyncBaseTransport):
            """Serve the fake pages."""

            def handle_request(self, request: httpx.Request) -> httpx.Response:
                """Answer a sync client.

                Args:
                    request: The request.

                Returns:
                    The response.
                """
                time.sleep(web.header_delay)
                return web.answer(request)

            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                """Answer an async client.

                Args:
                    request: The request.

                Returns:
                    The response.
                """
                await asyncio.sleep(web.header_delay)
                return web.answer(request)

        return Transport()


@pytest.fixture(autouse=True)
def web(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeWeb:
    """Replace the network, the home folder and each child process.

    Args:
        monkeypatch: Pytest fixture.
        tmp_path: Temp folder.

    Returns:
        The fake sites.
    """

    def no_process(*_args: Any, **_kwargs: Any) -> None:
        """Refuse a child process that a test did not ask for."""
        raise AssertionError("a test started a process")

    fake = FakeWeb()
    monkeypatch.setattr(socket, "getaddrinfo", fake.getaddrinfo)
    monkeypatch.setattr(server_icons, "_PinnedTransport", fake.transport)
    monkeypatch.setattr(subprocess, "run", no_process)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return fake


@pytest.fixture
def find(tmp_path: Path) -> Callable[..., str | None]:
    """Return a search with an empty ``PATH`` and the temp home folder.

    Args:
        tmp_path: Temp folder.

    Returns:
        A function from the subject's fields to the logo.
    """

    def search(environ: dict[str, str] | None = None, **fields: Any) -> str | None:
        """Search for one logo.

        Args:
            environ: Extra environment variables.
            **fields: The fields of the subject.

        Returns:
            The logo.
        """
        base = {"HOME": str(tmp_path / "home"), "PATH": str(tmp_path / "bin")}
        return find_icon(tmp_path / "state", IconSubject(**fields), {**base, **(environ or {})})

    return search


# Sources


def test_the_sources_go_in_order(web: FakeWeb, find: Callable[..., str | None], tmp_path: Path) -> None:
    """The declared icon wins, then the server's site, then its command, then its website."""
    sources = {
        "https://cdn.acme.com/logo.png": PNG + b"declared",
        "https://mcp.acme.com/favicon.ico": PNG + b"url",
        "https://remote.dev/favicon.ico": PNG + b"command",
        "https://acme.org/favicon.ico": PNG + b"website",
    }
    web.pages.update(sources)
    fields = {
        "declared": ("https://cdn.acme.com/logo.png",),
        "url": "https://mcp.acme.com/mcp",
        "command": "mcp-remote",
        "args": ("https://remote.dev/mcp",),
        "website": "https://acme.org/docs",
    }

    for address, data in sources.items():
        assert find(**fields) == _url_of(data)
        del web.pages[address]
        shutil.rmtree(tmp_path / "state")
    assert find(**fields) is None


def test_a_site_logo_comes_from_the_best_link_of_the_page(web: FakeWeb, find: Callable[..., str | None]) -> None:
    """A vector icon wins over a small one, and a relative link counts from the final address."""
    web.pages["https://mcp.acme.com/"] = httpx.Response(301, headers={"location": "https://www.acme.com/en/"})
    web.pages["https://www.acme.com/en/"] = (
        b'<link rel="icon" sizes="16x16" href="/small.png"><link rel="icon" type="image/svg+xml" href="logo.svg">'
    )
    web.pages["https://www.acme.com/en/logo.svg"] = SVG
    web.pages["https://www.acme.com/small.png"] = PNG

    assert find(url="https://mcp.acme.com/mcp") == _url_of(SVG, "image/svg+xml")


def test_a_page_that_the_parser_refuses_still_gives_its_logo(web: FakeWeb, find: Callable[..., str | None]) -> None:
    """A malformed declaration in a page does not end the search."""
    web.pages["https://acme.com/"] = b'<link rel="icon" href="/logo.png"><![foo]><p>'
    web.pages["https://acme.com/logo.png"] = PNG

    assert find(url="https://acme.com/mcp") == _url_of(PNG)


@pytest.mark.parametrize(
    "bad", ["data:image/png;base64,é", "data:image/png;base64,%%", "data:text/html,<b>", "x:y", ""]
)
def test_a_bad_declared_icon_falls_through(web: FakeWeb, find: Callable[..., str | None], bad: str) -> None:
    """A server's bad icon leaves the later sources in use."""
    web.pages["https://acme.com/favicon.ico"] = PNG

    assert find(declared=(bad,), url="https://acme.com/mcp") == _url_of(PNG)


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (PNG, "image/png"),
        (JPEG, "image/jpeg"),
        (b"GIF89a....", "image/gif"),
        (b"RIFF\0\0\0\0WEBPVP8 ", "image/webp"),
        (b"\0\0\x01\0\x01\0", "image/x-icon"),
        (SVG, "image/svg+xml"),
        (b'<?xml version="1.0"?><!-- a -->' + SVG, "image/svg+xml"),
        (b"<!-- a --><!doctype html><html><body>" + SVG, None),
        (b'<?xml version="1.0"?><html>' + SVG, None),
        (b"<!doctype html><html></html>", None),
        (b"<script>alert(1)</script>", None),
        (b"", None),
    ],
)
def test_the_type_comes_from_the_bytes(data: bytes, kind: str | None) -> None:
    """The bytes decide the type, and a page is never an image."""
    assert server_icons._data_url(data) == (_url_of(data, kind) if kind else None)


# What can leave this Mac


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "nas",
        "nas.local",
        "mcp.internal",
        "wiki.corp",
        "git.lan",
        "box.home.arpa",
        "a.intranet",
        "x.localhost",
        "nas.local.",
        "192.168.1.8",
        "10.0.0.5",
        "8.8.8.8",
        "0x7f.0x1",
        "[::1]",
    ],
)
def test_a_private_host_is_never_looked_up(web: FakeWeb, find: Callable[..., str | None], host: str) -> None:
    """No lookup and no request leaves for a private name or an address, or for a part of it."""
    assert find(url=f"https://{host}/mcp", website=f"https://{host}/", declared=(f"https://{host}/a.png",)) is None
    assert web.lookups == []
    assert web.requests == []


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "100.100.1.1"])
def test_a_public_name_with_a_private_address_gets_no_request(
    web: FakeWeb, find: Callable[..., str | None], address: str
) -> None:
    """The DNS answer is checked, not only the name."""
    web.addresses["acme.com"] = address

    assert find(url="https://acme.com/mcp") is None
    assert web.requests == []


@pytest.mark.parametrize(
    "location",
    ["https://inside.example.org/", "http://acme.com/plain", "https://nas.local/", "https://user:pw@evil.com/"],
)
def test_each_redirect_is_checked_as_a_new_address(
    web: FakeWeb, find: Callable[..., str | None], location: str
) -> None:
    """A redirect to a private address, a private name, plain HTTP or a login ends the read."""
    web.addresses["inside.example.org"] = "10.0.0.5"
    web.pages["https://acme.com/"] = httpx.Response(302, headers={"location": location})
    web.pages["https://acme.com/favicon.ico"] = httpx.Response(302, headers={"location": location})

    assert find(url="https://acme.com/mcp") is None
    assert web.urls == ["https://acme.com/", "https://acme.com/favicon.ico"]


def test_a_redirect_loop_ends(web: FakeWeb, find: Callable[..., str | None]) -> None:
    """The search follows a small number of redirects."""
    web.pages["https://acme.com/a.png"] = httpx.Response(302, headers={"location": "/b.png"})
    web.pages["https://acme.com/b.png"] = httpx.Response(302, headers={"location": "/a.png"})

    assert find(declared=("https://acme.com/a.png",)) is None
    assert len(web.requests) == server_icons._MAX_REDIRECTS + 1


def test_secrets_never_leave(web: FakeWeb, find: Callable[..., str | None], tmp_path: Path) -> None:
    """A path, a query, a login and an argument value stay on this Mac, and so does the cache."""
    find(url=f"https://user:{SECRET}@mcp.acme.com/{SECRET}?key={SECRET}")
    find(command="npx", args=("-y", "@acme/files", "--token", SECRET, "-p", SECRET, f"https://b.dev/{SECRET}"))
    find(command="npx", args=("mcp-remote", f"https://u:{SECRET}@b.dev/{SECRET}", "--header", SECRET))
    find(command="uvx", args=("files-mcp", "--from", SECRET))
    find(command="docker", args=("run", "-e", f"KEY={SECRET}", f"https://u:{SECRET}@c.dev/"))

    sent = [f"{request.url} {request.headers}" for request in web.requests]
    assert web.requests
    assert not [line for line in sent if SECRET in line]
    assert not [name for name in web.lookups if SECRET in name]
    for file in (tmp_path / "state" / server_icons.ICON_FOLDER).iterdir():
        assert SECRET not in file.name + file.read_text()


@pytest.mark.parametrize(
    ("host", "sites"),
    [
        ("mcp.api.acme.com", ["mcp.api.acme.com", "api.acme.com", "acme.com"]),
        ("mcp.acme.co.uk", ["mcp.acme.co.uk", "acme.co.uk"]),
        ("me.vercel.app", ["me.vercel.app"]),
        ("bucket.s3.amazonaws.com", ["bucket.s3.amazonaws.com"]),
        ("svc-1.us-central1.run.app", ["svc-1.us-central1.run.app"]),
        ("ref.supabase.co", ["ref.supabase.co"]),
        ("me--app.modal.run", ["me--app.modal.run"]),
        ("me-space.hf.space", ["me-space.hf.space"]),
        ("a-b.trycloudflare.com", ["a-b.trycloudflare.com"]),
        ("a.ngrok-free.app", ["a.ngrok-free.app"]),
        ("mac.tail1.ts.net", ["mac.tail1.ts.net"]),
        ("d1.cloudfront.net", ["d1.cloudfront.net"]),
        ("me.up.railway.app", ["me.up.railway.app"]),
        ("x.lambda-url.us-east-1.on.aws", ["x.lambda-url.us-east-1.on.aws"]),
        ("me.azurestaticapps.net", ["me.azurestaticapps.net"]),
        ("mcp.acme.or.jp", ["mcp.acme.or.jp", "acme.or.jp"]),
        ("192.168.1.50", []),
        ("3232235826", []),
        ("0xc0.0xa8.0x1.0x32", []),
        ("vercel.app", []),
    ],
)
def test_a_customer_host_never_gets_the_logo_of_its_hosting_company(host: str, sites: list[str]) -> None:
    """The parent sites are tried only when the owner of the server owns them."""
    assert list(server_icons._sites(host)) == sites


# Packages


@pytest.mark.parametrize(
    ("command", "args", "asked"),
    [
        ("npx", ["-y", "@acme/files@1.2.0"], "https://registry.npmjs.org/@acme%2Ffiles/latest"),
        ("npx", ["--yes", "--package=files-mcp", "serve"], "https://registry.npmjs.org/files-mcp/latest"),
        ("npx", ["-p", "files-mcp@latest", "serve"], "https://registry.npmjs.org/files-mcp/latest"),
        ("npx", ["mysql-mcp", "-p", "password"], "https://registry.npmjs.org/mysql-mcp/latest"),
        ("npx", ["mysql-mcp", "--api-url", "https://db.acme.com"], "https://registry.npmjs.org/mysql-mcp/latest"),
        ("uvx", ["files-mcp", "--from", "alice"], "https://pypi.org/pypi/files-mcp/json"),
        ("npx", ["run"], "https://registry.npmjs.org/run/latest"),
        ("/opt/bin/bunx", ["--bun", "files-mcp"], "https://registry.npmjs.org/files-mcp/latest"),
        ("uvx", ["files-mcp[all]==1.0"], "https://pypi.org/pypi/files-mcp/json"),
        ("uvx", ["-p", "3.12", "files-mcp"], "https://pypi.org/pypi/files-mcp/json"),
        ("uvx", ["--python", "3.12", "--with", "extra", "files-mcp"], "https://pypi.org/pypi/files-mcp/json"),
        ("uvx", ["--python=3.12", "--from", "acme-files>=2", "serve"], "https://pypi.org/pypi/acme-files/json"),
        ("pipx", ["run", "--spec", "acme-files", "serve"], "https://pypi.org/pypi/acme-files/json"),
        ("pipx", ["run", "files-mcp"], "https://pypi.org/pypi/files-mcp/json"),
        # Not a package of the public registry, or not known to be one.
        ("npx", ["github:acme/private-mcp"], None),
        ("npx", ["acme/private-mcp"], None),
        ("npx", ["git+ssh://git@git.acme.com/private.git"], None),
        ("npx", ["./private-mcp"], None),
        ("npx", ["-c", "private-mcp --serve"], None),
        ("npx", ["--prefix", "/work/acme", "private-mcp"], None),
        ("uvx", ["--project", "/work/acme", "private-mcp"], None),
        ("npx", ["-n", "private-value", "files-mcp"], None),
        ("npx", ["--unknown-option", "private-value", "files-mcp"], None),
        ("npx", ["--registry", "https://npm.acme.com", "private-mcp"], None),
        ("npx", ["--registry=https://npm.acme.com", "private-mcp"], None),
        ("uvx", ["--from", "git+https://git.acme.com/private", "serve"], None),
        ("uvx", ["--index-url", "https://pip.acme.com", "private-mcp"], None),
        ("uvx", ["--index", "https://pip.acme.com", "private-mcp"], None),
        ("uvx", ["--default-index=https://pip.acme.com", "private-mcp"], None),
        ("uvx", ["-i", "https://pip.acme.com", "private-mcp"], None),
        ("pipx", ["run", "--index-url", "https://pip.acme.com", "private-mcp"], None),
        ("npx", ["--python", "private-value", "files-mcp"], None),
        ("uvx", ["--loglevel", "private-value", "files-mcp"], None),
        ("npx", [], None),
        ("npx", ["-y"], None),
        ("npx", ["-p"], None),
    ],
)
def test_only_the_name_of_a_public_package_is_asked(
    web: FakeWeb, find: Callable[..., str | None], command: str, args: list[str], asked: str | None
) -> None:
    """The registry learns the package that the runner takes from it, and nothing else."""
    find(command=command, args=tuple(args))

    assert web.urls == ([asked] if asked else [])


@pytest.mark.parametrize(
    ("command", "package", "environ", "file", "text", "asks"),
    [
        ("npx", "p-mcp", {}, None, "", True),
        ("npx", "p-mcp", {"NPM_CONFIG_REGISTRY": "https://npm.acme.com"}, None, "", False),
        ("npx", "p-mcp", {"npm_config_registry": "https://registry.npmjs.org/"}, None, "", True),
        ("npx", "p-mcp", {}, ".npmrc", "registry = https://npm.acme.com/\n", False),
        ("npx", "p-mcp", {}, ".npmrc", "registry=https://registry.npmjs.org/\n", True),
        ("npx", "p-mcp", {}, ".npmrc", "@acme:registry=https://npm.acme.com/\n", True),
        ("npx", "@acme/p-mcp", {}, ".npmrc", "color=false\n@acme:registry=https://npm.acme.com/\n", False),
        ("npx", "p-mcp", {}, ".npmrc", "//registry.npmjs.org/:_authToken=x\n", True),
        ("bunx", "p-mcp", {}, ".bunfig.toml", '[install]\nregistry = "https://npm.acme.com"\n', False),
        ("uvx", "p-mcp", {}, None, "", True),
        ("uvx", "p-mcp", {"UV_INDEX_URL": "https://pip.acme.com"}, None, "", False),
        ("uvx", "p-mcp", {"UV_DEFAULT_INDEX": "https://pip.acme.com"}, None, "", False),
        ("pipx", "p-mcp", {"PIP_INDEX_URL": "https://pip.acme.com"}, None, "", False),
        ("uvx", "p-mcp", {}, ".config/uv/uv.toml", '[[index]]\nurl = "https://pip.acme.com"\n', False),
        ("uvx", "p-mcp", {}, ".config/uv/uv.toml", 'index-url = "https://pip.acme.com"\n', False),
        ("uvx", "p-mcp", {}, ".config/uv/uv.toml", "native-tls = true\n", True),
        ("pipx", "p-mcp", {}, ".config/pip/pip.conf", "[global]\nindex-url = https://pip.acme.com\n", False),
    ],
)
def test_the_public_registry_never_learns_a_package_of_an_own_registry(
    web: FakeWeb,
    find: Callable[..., str | None],
    tmp_path: Path,
    command: str,
    package: str,
    environ: dict[str, str],
    file: str | None,
    text: str,
    asks: bool,
) -> None:
    """A registry that this Mac's settings name keeps the package name private."""
    if file:
        path = tmp_path / "home" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    find(environ=environ, command=command, args=("run", package) if command == "pipx" else (package,))

    assert bool(web.requests) is asks


@pytest.mark.parametrize("name", ["NPM_CONFIG_REGISTRY", "npm_config_userconfig"])
def test_a_registry_variable_of_the_server_keeps_its_package_private(
    web: FakeWeb, find: Callable[..., str | None], name: str
) -> None:
    """The server's own variables count, though only their names are known."""
    find(command="npx", args=("private-mcp",), env=(name,))

    assert web.requests == []


@pytest.mark.parametrize(
    ("command", "args", "first"),
    [
        ("npx", ("-y", "mcp-remote@latest", "https://mcp.acme.com/sse", "--header", "a"), "https://mcp.acme.com/"),
        ("uvx", ("mcp-proxy", "https://mcp.acme.com/sse"), "https://mcp.acme.com/"),
        ("/opt/bin/mcp-remote", ("https://mcp.acme.com/sse",), "https://mcp.acme.com/"),
        ("npx", ("mcp-remote", "--header", "https://mcp.acme.com/"), "https://registry.npmjs.org/mcp-remote/latest"),
        ("docker", ("run", "https://mcp.acme.com/"), None),
        ("/opt/bin/files-mcp", ("https://mcp.acme.com/",), None),
    ],
)
def test_only_a_known_bridge_names_its_server(
    web: FakeWeb, find: Callable[..., str | None], command: str, args: tuple[str, ...], first: str | None
) -> None:
    """An address in the arguments of another command can be a private setting."""
    find(command=command, args=args)

    assert web.urls[:1] == ([first] if first else [])


def test_a_package_logo_comes_from_its_project(web: FakeWeb, find: Callable[..., str | None]) -> None:
    """The homepage goes first, then the GitHub owner."""
    web.pages["https://registry.npmjs.org/files-mcp/latest"] = json.dumps(
        {"homepage": "https://acme.com/files", "repository": {"url": "git+https://github.com/acme/files.git"}}
    ).encode()
    web.pages["https://github.com/acme.png?size=64"] = PNG

    assert find(command="npx", args=("files-mcp",)) == _url_of(PNG)
    assert "https://acme.com/favicon.ico" in web.urls


@pytest.mark.parametrize("answer", [b"not json", b"[]", b'{"info": []}', b'{"info": {"project_urls": [1]}}'])
def test_a_bad_registry_answer_gives_no_logo(web: FakeWeb, find: Callable[..., str | None], answer: bytes) -> None:
    """A registry answer of another form is no error."""
    web.pages["https://pypi.org/pypi/files-mcp/json"] = answer

    assert find(command="uvx", args=("files-mcp",)) is None


@pytest.mark.parametrize(
    ("link", "asked"),
    [
        ("https://github.com/acme", "https://github.com/acme.png?size=64"),
        ("https://github.com/acme/files#readme", "https://github.com/acme.png?size=64"),
        ("git+ssh://git@github.com/acme/files.git", "https://github.com/acme.png?size=64"),
        ("git@github.com:acme/files.git", "https://github.com/acme.png?size=64"),
        ("github:acme/files", "https://github.com/acme.png?size=64"),
        ("acme/files", "https://github.com/acme.png?size=64"),
        ("https://docs.github.com/en/rest", "https://docs.github.com/"),
        ("https://notgithub.com/acme/x", "https://notgithub.com/"),
        # The code host's own logo is not the logo of the project.
        ("https://github.com/sponsors/acme", None),
        ("https://gitlab.com/acme/files", None),
        ("https://www.npmjs.com/package/files-mcp", None),
        ("https://pypi.org/project/files-mcp/", None),
        ("ftp://acme.com/files", None),
    ],
)
def test_a_project_link_gives_the_owner_or_the_site(web: FakeWeb, link: str, asked: str | None) -> None:
    """Only a real GitHub link gives the owner's picture."""
    server_icons._link_icon(link, server_icons._Limit(time.monotonic() + 5))

    assert web.urls[:1] == ([asked] if asked else [])


# Programs on this Mac


def _app(tmp_path: Path, plist: bytes) -> Path:
    """Write a Mac app with one command.

    Args:
        tmp_path: Temp folder.
        plist: Its ``Info.plist``.

    Returns:
        The command.
    """
    contents = tmp_path / "Acme.app" / "Contents"
    (contents / "Resources").mkdir(parents=True)
    (contents / "Resources" / "acme.icns").write_bytes(b"icns")
    (contents / "Info.plist").write_bytes(plist)
    command = contents / "acme-mcp"
    command.write_text("#!/bin/sh\nexit 1\n")
    command.chmod(0o755)
    return command


def test_a_command_of_an_app_gets_the_icon_of_the_app(
    tmp_path: Path, web: FakeWeb, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only ``sips`` runs, never the command, and nothing leaves this Mac."""
    commands: list[str] = []

    def sips(argv: list[str], **_kwargs: Any) -> None:
        """Write the converted icon.

        Args:
            argv: The command line.
        """
        commands.append(argv[0])
        Path(argv[-1]).write_bytes(PNG)

    monkeypatch.setattr(subprocess, "run", sips)
    command = _app(tmp_path, plistlib.dumps({"CFBundleIconFile": "acme"}))

    assert find(command=str(command)) == _url_of(PNG)
    assert commands == ["/usr/bin/sips"]
    assert web.requests == []


@pytest.mark.parametrize("plist", [b"<?xml version='1.0'?><plist><dict>", b"junk", plistlib.dumps(["a"]), b""])
def test_a_bad_app_bundle_gives_no_logo(tmp_path: Path, find: Callable[..., str | None], plist: bytes) -> None:
    """A malformed ``Info.plist`` is no error."""
    assert find(command=str(_app(tmp_path, plist))) is None


def test_a_script_gets_the_logo_of_its_package(web: FakeWeb, tmp_path: Path, find: Callable[..., str | None]) -> None:
    """An interpreter's script names the project through its ``package.json``."""
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "package.json").write_text(json.dumps({"repository": "acme/files"}))
    web.pages["https://github.com/acme.png?size=64"] = PNG

    assert find(command="node", args=(str(tmp_path / "files" / "index.js"),)) == _url_of(PNG)


@pytest.mark.parametrize("fault", ["nested", "unreadable", "null"])
def test_a_source_that_breaks_leaves_the_next_one_in_use(
    web: FakeWeb, tmp_path: Path, find: Callable[..., str | None], fault: str
) -> None:
    """A deep ``package.json``, a closed folder or a bad path is no error."""
    folder = tmp_path / "files"
    folder.mkdir()
    (folder / "package.json").write_text("[" * 100_000 if fault == "nested" else "{}")
    web.pages["https://acme.org/favicon.ico"] = PNG
    if fault == "unreadable":
        folder.chmod(0)
    script = str(folder / ("a\0.js" if fault == "null" else "a.js"))
    try:
        assert find(command="node", args=(script,), website="https://acme.org/") == _url_of(PNG)
    finally:
        folder.chmod(0o755)


@pytest.mark.parametrize("command", ["npm", "pnpm", "yarn"])
def test_a_package_manager_does_not_give_its_own_logo(
    web: FakeWeb, tmp_path: Path, find: Callable[..., str | None], command: str
) -> None:
    """``npm run serve`` is not a server of npm's makers."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "package.json").write_text(json.dumps({"repository": "npm/cli"}))
    (tmp_path / "bin" / command).write_text("")
    (tmp_path / "bin" / command).chmod(0o755)

    assert find(command=command, args=("run", "serve")) is None
    assert web.requests == []


# Limits


def test_a_file_over_the_byte_limit_is_not_shown(
    web: FakeWeb, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cut image would not show, so the next source goes on."""
    monkeypatch.setattr(server_icons, "_MAX_BYTES", 64)
    web.pages["https://acme.com/big.png"] = PNG + b"\0" * 64
    web.pages["https://acme.com/favicon.ico"] = PNG

    assert find(declared=("https://acme.com/big.png",), url="https://acme.com/") == _url_of(PNG)


def test_a_compressed_answer_is_refused(web: FakeWeb, find: Callable[..., str | None]) -> None:
    """A few bytes can grow to gigabytes, so the search asks for plain bytes and takes no others."""
    web.pages["https://acme.com/a.png"] = httpx.Response(
        200, headers={"content-encoding": "gzip"}, content=gzip.compress(PNG)
    )

    assert find(declared=("https://acme.com/a.png",)) is None
    assert web.requests[0].headers["accept-encoding"] == "identity"


@pytest.mark.parametrize("slow", ["lookup", "headers", "body"])
def test_the_whole_search_ends_at_its_time_limit(
    web: FakeWeb, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch, slow: str
) -> None:
    """A slow DNS server, slow headers or a body that drips cannot hold the thread."""
    monkeypatch.setattr(server_icons, "_SEARCH_SECONDS", 0.3)
    web.lookup_delay = 2.0 if slow == "lookup" else 0.0
    web.header_delay = 2.0 if slow == "headers" else 0.0
    web.pages["https://acme.com/"] = httpx.Response(200, stream=SlowBody())

    started = time.monotonic()
    assert find(url="https://acme.com/mcp") is None
    assert time.monotonic() - started < 1.0


# Cache


def _cached(tmp_path: Path) -> Path:
    """Return the one cache file.

    Args:
        tmp_path: Temp folder.

    Returns:
        The file.
    """
    (file,) = (tmp_path / "state" / server_icons.ICON_FOLDER).iterdir()
    return file


@pytest.mark.parametrize(
    ("hit", "seconds"), [(True, server_icons._FOUND_SECONDS), (False, server_icons._MISSING_SECONDS)]
)
def test_a_result_is_kept_until_it_expires(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, hit: bool, seconds: int
) -> None:
    """A logo and a miss both come from the cache, each for its own time."""
    if hit:
        web.pages["https://acme.com/favicon.ico"] = PNG
    expected = _url_of(PNG) if hit else None
    assert find(url="https://acme.com/") == expected
    asked = len(web.requests)

    moment = time.time() - seconds + 60
    os.utime(_cached(tmp_path), (moment, moment))
    assert find(url="https://acme.com/") == expected
    assert len(web.requests) == asked

    moment = time.time() - seconds - 60
    os.utime(_cached(tmp_path), (moment, moment))
    assert find(url="https://acme.com/") == expected
    assert len(web.requests) == 2 * asked


@pytest.mark.parametrize("fault", ["offline", "no_dns", "busy", "timeout"])
def test_a_failed_read_is_kept_only_for_a_short_time(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """A moment with no network does not hide a logo for a day."""
    if fault == "busy":
        web.pages["https://acme.com/favicon.ico"] = httpx.Response(503)
    elif fault == "timeout":
        monkeypatch.setattr(server_icons, "_SEARCH_SECONDS", 0.0)
    else:
        setattr(web, fault, True)
    assert find(url="https://acme.com/") is None
    monkeypatch.setattr(server_icons, "_SEARCH_SECONDS", 15.0)
    web.offline = web.no_dns = False
    web.pages["https://acme.com/favicon.ico"] = PNG

    assert find(url="https://acme.com/") is None
    moment = time.time() - 600
    os.utime(_cached(tmp_path), (moment, moment))
    assert find(url="https://acme.com/") == _url_of(PNG)


@pytest.mark.parametrize("content", [b"\xff\xfe\x00", b"<html>", b"data:text/html;base64,AAAA"])
def test_a_corrupt_cache_file_is_replaced(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, content: bytes
) -> None:
    """A cache file that holds no logo starts a new search."""
    web.pages["https://acme.com/favicon.ico"] = PNG
    find(url="https://acme.com/")
    _cached(tmp_path).write_bytes(content)

    assert find(url="https://acme.com/") == _url_of(PNG)
    assert _cached(tmp_path).read_text() == _url_of(PNG)


def test_a_state_folder_that_cannot_be_written_still_gives_the_logo(web: FakeWeb, tmp_path: Path) -> None:
    """The cache is only a help."""
    web.pages["https://acme.com/favicon.ico"] = PNG
    (tmp_path / "state").write_text("a file, not a folder")

    assert find_icon(tmp_path / "state", IconSubject(url="https://acme.com/"), {}) == _url_of(PNG)
