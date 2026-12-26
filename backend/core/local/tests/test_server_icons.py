"""Tests for the logo search of an MCP server; the network, the home folder and ``sips`` are fakes."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import logging
import os
import plistlib
import queue
import shutil
import socket
import subprocess
import sys
import threading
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


def _write(path: Path, text: str) -> Path:
    """Write a file and its folders.

    Args:
        path: The file.
        text: Its content.

    Returns:
        The file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _npx(
    home: Path,
    name: str,
    resolved: str | None = None,
    folder: str = "a1",
    site: str = "https://acme.com",
    config: object = None,
) -> Path:
    """Write what ``npx`` keeps of one package.

    Args:
        home: The home folder.
        name: The package.
        resolved: The address that it came from; the public registry when it is not given.
        folder: The name of the cache folder.
        site: The homepage of the package.
        config: Its ``publishConfig``; a scoped package is public when it is not given.

    Returns:
        The cache folder of the package.
    """
    if config is None:
        config = {"access": "public"} if name.startswith("@") else {}
    entry = {"version": "1.0.0", "resolved": resolved or f"https://registry.npmjs.org/{name}/-/x-1.0.0.tgz"}
    cached = home / ".npm" / "_npx" / folder
    _write(cached / "package-lock.json", json.dumps({"packages": {f"node_modules/{name}": entry}}))
    manifest = {"name": name, "homepage": site, "publishConfig": config}
    _write(cached / "node_modules" / name / "package.json", json.dumps(manifest))
    return cached


def _uvx(home: Path, name: str, version: str = "1.0", site: str = "https://acme.com") -> Path:
    """Write what ``uvx`` keeps of one package of PyPI.

    Args:
        home: The home folder.
        name: The package, as uv writes it.
        version: Its version.
        site: The homepage of the package.

    Returns:
        The link to the unpacked wheel.
    """
    uv = home / ".cache" / "uv"
    wheel = uv / "archive-v0" / f"{name}-{version}"
    _write(wheel / f"{name}-{version}.dist-info" / "METADATA", f"Name: {name}\nProject-URL: Homepage, {site}\n\ntext\n")
    link = uv / "wheels-v8" / "pypi" / name / f"{version}-py3-none-any"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(Path("../../../archive-v0") / wheel.name)
    return link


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
    assert len(web.requests) == 5


def test_secrets_never_leave(web: FakeWeb, find: Callable[..., str | None], tmp_path: Path) -> None:
    """A path, a query, a login and an argument value stay on this Mac, and so does the cache."""
    _npx(tmp_path / "home", "@acme/files")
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
    ("command", "args", "name"),
    [
        ("npx", ["-y", "@acme/files@1.2.0"], "@acme/files"),
        ("npx", ["--yes", "--package=files-mcp", "serve"], "files-mcp"),
        ("npx", ["-p", "files-mcp@latest", "serve"], "files-mcp"),
        ("npx", ["files-mcp@>=1 <3"], "files-mcp"),
        ("npx", ["mysql-mcp", "-p", "password"], "mysql-mcp"),
        ("npx", ["mysql-mcp", "--api-url", "https://db.acme.com"], "mysql-mcp"),
        ("npx", ["--", "files-mcp"], "files-mcp"),
        ("/opt/bin/npx", ["run"], "run"),
        ("uvx", ["files-mcp", "--from", "alice"], "files-mcp"),
        ("uvx", ["Files_MCP[all]==1.0"], "files-mcp"),
        ("uvx", ["files-mcp@latest"], "files-mcp"),
        ("uvx", ["-p", "3.12", "files-mcp"], "files-mcp"),
        ("uvx", ["--python", "3.12", "--with", "extra", "files-mcp"], "files-mcp"),
        ("uvx", ["--python=3.12", "--from", "acme-files>=2", "serve"], "acme-files"),
    ],
)
def test_a_package_with_a_public_copy_gets_the_logo_of_its_project(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, command: str, args: list[str], name: str
) -> None:
    """The homepage comes from the runner's cache; no registry is asked."""
    (_npx if command.endswith("npx") else _uvx)(tmp_path / "home", name)
    web.pages["https://acme.com/favicon.ico"] = PNG

    assert find(command=command, args=tuple(args)) == _url_of(PNG)
    assert set(web.lookups) == {"acme.com"}


@pytest.mark.parametrize(
    ("command", "args"),
    [
        # A direct reference, though a public package has the same name.
        ("npx", ["private-mcp@git+ssh://git@git.acme.com/private.git"]),
        ("npx", ["private-mcp@github:acme/private-mcp"]),
        ("npx", ["private-mcp@acme/private-mcp"]),
        ("npx", ["private-mcp@https://user:token@npm.acme.com/x.tgz"]),
        ("npx", ["private-mcp@npm:other"]),
        ("npx", ["private-mcp@file:../x"]),
        ("npx", ["private-mcp@x.tgz"]),
        ("npx", ["github:acme/private-mcp"]),
        ("npx", ["acme/private-mcp"]),
        ("npx", ["git+ssh://git@git.acme.com/private.git"]),
        ("npx", ["./private-mcp"]),
        ("uvx", ["--from", "private-mcp @ git+https://git.acme.com/x", "serve"]),
        ("uvx", ["--from", "private-mcp@git+https://git.acme.com/x", "serve"]),
        ("uvx", ["--from", "git+https://git.acme.com/private", "serve"]),
        ("uvx", ["--from", "private_mcp-1.0-py3-none-any.whl", "serve"]),
        ("uvx", ["--from", "../private-mcp", "private-mcp"]),
        # An option that is not known, or that names another registry, project or cache.
        ("npx", ["-c", "private-mcp --serve"]),
        ("npx", ["--", "-p", "private-mcp", "serve"]),
        ("npx", ["--prefix", "/work/acme", "private-mcp"]),
        ("npx", ["--cache", "/work/acme", "private-mcp"]),
        ("npx", ["-n", "private-value", "private-mcp"]),
        ("npx", ["--registry", "https://npm.acme.com", "private-mcp"]),
        ("npx", ["--registry=https://npm.acme.com", "private-mcp"]),
        ("npx", ["--python", "private-value", "private-mcp"]),
        ("uvx", ["--project", "/work/acme", "private-mcp"]),
        ("uvx", ["--cache-dir", "/work/acme", "private-mcp"]),
        ("uvx", ["--index-url", "https://pip.acme.com", "private-mcp"]),
        ("uvx", ["--index=https://pip.acme.com", "private-mcp"]),
        ("uvx", ["-i", "https://pip.acme.com", "private-mcp"]),
        ("uvx", ["--loglevel", "private-value", "private-mcp"]),
        # These runners keep no proof of the source.
        ("bunx", ["private-mcp"]),
        ("bunx", ["private-mcp@git+https://git.acme.com/x"]),
        ("pnpx", ["private-mcp"]),
        ("pipx", ["run", "private-mcp"]),
        ("pipx", ["run", "--spec", "private-mcp @ git+https://git.acme.com/x", "serve"]),
        ("npx", []),
        ("npx", ["-y"]),
        ("npx", ["-p"]),
    ],
)
def test_any_other_form_of_a_package_sends_nothing(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, command: str, args: list[str]
) -> None:
    """Public copies of the same name in both caches do not prove these forms public."""
    for name in ("private-mcp", "private-value", "x", "serve"):
        _npx(tmp_path / "home", name, folder=name)
        _uvx(tmp_path / "home", name)

    assert find(command=command, args=tuple(args)) is None
    assert web.lookups == []


@pytest.mark.parametrize("command", ["npx", "uvx"])
@pytest.mark.parametrize(
    ("file", "text"),
    [
        (None, ""),
        (".npmrc", "registry = https://registry.npmjs.org/\n"),
        (".config/uv/uv.toml", "native-tls = true\n"),
        (".npm/_npx/.DS_Store", ""),
        (".cache/uv/CACHEDIR.TAG", ""),
        (".cache/uv/simple-v18/pypi/private-mcp.rkyv", ""),
        (".cache/uv/wheels-v8/pypi/private-mcp/1.0-py3-none-any.msgpack", ""),
    ],
)
def test_a_package_with_no_copy_in_the_cache_sends_nothing(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, command: str, file: str | None, text: str
) -> None:
    """Without a proof the name stays here, also when no setting names another registry."""
    if file:
        _write(tmp_path / "home" / file, text)
    _npx(tmp_path / "home", "other")
    _uvx(tmp_path / "home", "other")

    assert find(command=command, args=("private-mcp",)) is None
    assert web.lookups == []


@pytest.mark.parametrize(
    "resolved",
    [
        "https://npm.acme.com/files-mcp/-/files-mcp-1.0.0.tgz",
        "git+ssh://git@github.com/acme/files-mcp.git#abc",
        "file:../files-mcp",
        "http://registry.npmjs.org/files-mcp/-/files-mcp-1.0.0.tgz",
        "https://registry.npmjs.org.acme.com/files-mcp/-/files-mcp-1.0.0.tgz",
        # An alias: the folder has the name, but the package is another one.
        "https://registry.npmjs.org/other/-/other-1.0.0.tgz",
    ],
)
@pytest.mark.parametrize("mixed", [False, True])
def test_an_npx_copy_of_another_source_sends_nothing(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, resolved: str, mixed: bool
) -> None:
    """One private copy is enough, also next to a public one."""
    _npx(tmp_path / "home", "files-mcp", resolved, folder="b2")
    if mixed:
        _npx(tmp_path / "home", "files-mcp", folder="a1")
        _npx(tmp_path / "home", "files-mcp", folder="c3")

    assert find(command="npx", args=("files-mcp",)) is None
    assert web.lookups == []


@pytest.mark.parametrize(
    "config", [{}, {"access": "restricted"}, {"access": None}, {"access": ["public"]}, "public", []]
)
def test_a_scoped_package_that_does_not_say_it_is_public_sends_nothing(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, config: object
) -> None:
    """A private package of npmjs.org has the same address form as a public one."""
    _npx(tmp_path / "home", "@acme/files", config=config)

    assert find(command="npx", args=("@acme/files",)) is None
    assert web.lookups == []


@pytest.mark.parametrize(
    "private",
    [
        "wheels-v8/index/f00d/files-mcp/1.0-py3-none-any.http",
        "wheels-v5/url/f00d/files-mcp/1.0-py3-none-any.http",
        "sdists-v11/index/f00d/files-mcp/1.0/revision.http",
        "sdists-v11/git/f00d/abc/files_mcp-1.0-py3-none-any.whl",
        "sdists-v11/path/f00d/abc/Files.MCP-1.0-py3-none-any.whl",
        "sdists-v11/editable/f00d/abc/files_mcp-1.0-py3-none-any.whl",
        # uv adds a folder when the build has its own settings.
        "sdists-v11/git/f00d/abc/5e77/files_mcp-1.0-py3-none-any.whl",
        "sdists-v11/url/f00d/abc/5e77/files_mcp-1.0-py3-none-any.whl",
        "wheels-v9/new-kind/f00d/files-mcp/1.0",
    ],
)
def test_a_uvx_copy_of_another_source_sends_nothing(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, private: str
) -> None:
    """A copy from an own index, a repository, an address or a folder makes the name private."""
    _uvx(tmp_path / "home", "files-mcp")
    _write(tmp_path / "home" / ".cache" / "uv" / private, "")

    assert find(command="uvx", args=("files-mcp",)) is None
    assert web.lookups == []


def test_another_package_of_another_source_changes_nothing(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path
) -> None:
    """The link to the unpacked wheel of another package does not stop the search."""
    uv = tmp_path / "home" / ".cache" / "uv"
    _uvx(tmp_path / "home", "files-mcp")
    _write(uv / "sdists-v11" / "git" / "f00d" / "abc" / "5e77" / "other-1.0-py3-none-any.whl", "")
    for entry in ("wheels-v8/url/f00d/other/1.0", "sdists-v11/path/f00d/abc/other-1.0"):
        (uv / entry).parent.mkdir(parents=True)
        (uv / entry).symlink_to(uv / "archive-v0")
    web.pages["https://acme.com/favicon.ico"] = PNG

    assert find(command="uvx", args=("files-mcp",)) == _url_of(PNG)


def test_the_newest_copy_names_the_project(web: FakeWeb, find: Callable[..., str | None], tmp_path: Path) -> None:
    """A project can move, so the last installed version counts."""
    home = tmp_path / "home"
    old, new = "https://old.acme.com", "https://new.acme.org"
    for folder, site, age in (("a1", old, 90), ("b2", new, 10), ("c3", old, 50)):
        lock = _npx(home, "files-mcp", folder=folder, site=site) / "package-lock.json"
        link = _uvx(home, "files-mcp", version=folder, site=site)
        os.utime(lock, (time.time() - age, time.time() - age))
        os.utime(link, (time.time() - age, time.time() - age), follow_symlinks=False)
    # uv also keeps files beside the links to the wheels.
    _write(home / ".cache/uv/wheels-v8/pypi/files-mcp/d4-py3-none-any.msgpack", "")
    web.pages["https://new.acme.org/favicon.ico"] = PNG

    assert find(command="npx", args=("files-mcp",)) == _url_of(PNG)
    assert find(command="uvx", args=("files-mcp",)) == _url_of(PNG)
    assert set(web.lookups) == {"new.acme.org"}


NPX = ".npm/_npx/a1"
UVX = ".cache/uv/archive-v0/files-mcp-1.0/files-mcp-1.0.dist-info/METADATA"


@pytest.mark.parametrize(
    ("command", "file", "fault"),
    [
        ("npx", f"{NPX}/package-lock.json", "not json"),
        ("npx", f"{NPX}/package-lock.json", "[]"),
        ("npx", f"{NPX}/package-lock.json", '{"packages": {}}'),
        ("npx", f"{NPX}/package-lock.json", '{"packages": {"node_modules/files-mcp": {"link": true}}}'),
        ("npx", f"{NPX}/package-lock.json", "[" * 100_000),
        ("npx", f"{NPX}/package-lock.json", "large"),
        ("npx", f"{NPX}/package-lock.json", "gone"),
        ("npx", f"{NPX}/package-lock.json", "link"),
        ("npx", f"{NPX}/package-lock.json", "pipe"),
        ("npx", f"{NPX}/node_modules/files-mcp/package.json", "not json"),
        ("npx", f"{NPX}/node_modules/files-mcp/package.json", "large"),
        ("npx", f"{NPX}/node_modules/files-mcp/package.json", "link"),
        ("npx", f"{NPX}/node_modules/files-mcp", "link"),
        ("npx", NPX, "closed"),
        ("npx", ".npm/_npx/z9", "closed"),
        ("npx", ".npm/_npx", "link"),
        ("npx", ".npm/_npx", "closed"),
        ("npx", ".npm/_npx", "crowd"),
        ("uvx", UVX, "large"),
        ("uvx", UVX, "gone"),
        ("uvx", UVX, "link"),
        ("uvx", UVX, "pipe"),
        ("uvx", ".cache/uv/archive-v0/files-mcp-1.0", "link"),
        ("uvx", ".cache/uv/wheels-v8/pypi/files-mcp", "link"),
        ("uvx", ".cache/uv/wheels-v8/index", "closed"),
        ("uvx", ".cache/uv/wheels-v8/index", "crowd"),
        ("uvx", ".cache/uv/wheels-v8/index", "loop"),
    ],
)
def test_a_cache_that_cannot_be_read_proves_nothing(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, command: str, file: str, fault: str
) -> None:
    """A broken, large, closed or linked part of the cache sends nothing and breaks nothing."""
    home = tmp_path / "home"
    _npx(home, "files-mcp")
    _uvx(home, "files-mcp")
    path = home / file
    if fault == "large":
        path.write_text(path.read_text().rstrip() + " " * server_icons._MAX_BYTES)
    elif fault == "gone":
        path.unlink()
    elif fault == "link":
        path.rename(tmp_path / "outside")
        path.symlink_to(tmp_path / "outside")
    elif fault == "pipe":
        path.unlink()
        os.mkfifo(path)
    elif fault == "closed":
        path.mkdir(exist_ok=True)
        path.chmod(0)
    elif fault == "crowd":
        path.mkdir(exist_ok=True)
        for number in range(server_icons._MAX_ENTRIES + 1):
            (path / f"z{number}").touch()
    elif fault == "loop":
        path.symlink_to(path)
    else:
        path.write_text(fault)
    try:
        assert find(command=command, args=("files-mcp",)) is None
        assert web.lookups == []
    finally:
        if fault == "closed":
            path.chmod(0o755)


def test_no_folder_outside_the_cache_is_listed(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link to a wheel can point anywhere."""
    home = tmp_path / "home"
    _uvx(home, "files-mcp")
    wheel = home / ".cache/uv/archive-v0/files-mcp-1.0"
    wheel.rename(tmp_path / "outside")
    wheel.symlink_to(tmp_path / "outside")
    listed: list[Path] = []
    scandir = os.scandir

    def spy(folder: Path) -> Any:
        """Record a listed folder.

        Args:
            folder: The folder.

        Returns:
            Its entries.
        """
        listed.append(folder)
        return scandir(folder)

    monkeypatch.setattr(os, "scandir", spy)

    assert find(command="uvx", args=("files-mcp",)) is None
    assert listed
    assert all(folder.is_relative_to(home) for folder in listed)


@pytest.mark.parametrize("command", ["npx", "uvx"])
def test_a_server_that_ran_after_the_first_look_gets_its_logo_soon(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, command: str
) -> None:
    """A missing proof is not kept for a day."""
    web.pages["https://acme.com/favicon.ico"] = PNG
    assert find(command=command, args=("files-mcp",)) is None

    (_npx if command == "npx" else _uvx)(tmp_path / "home", "files-mcp")
    moment = time.time() - 600
    os.utime(_cached(tmp_path), (moment, moment))
    assert find(command=command, args=("files-mcp",)) == _url_of(PNG)


def test_a_slow_cache_ends_at_the_time_limit(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The look into the cache is a part of the search."""
    _npx(tmp_path / "home", "files-mcp")
    listed: list[Any] = []
    monkeypatch.setattr(server_icons, "_SEARCH_SECONDS", 0.0)
    # pytest can remove tmp_path before it undoes a patch, and the removal needs the real scandir.
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", listed.append)
        assert find(command="npx", args=("files-mcp",)) is None
    assert listed == []


def test_no_file_of_the_cache_is_read_after_the_time_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cache can hold thousands of copies, each with a large lock file."""
    for folder in ("a1", "b2", "c3"):
        _npx(tmp_path, "files-mcp", folder=folder)
    limit = server_icons._Limit(time.monotonic() + 60)
    inside = server_icons._inside
    read: list[Path] = []

    def spy(root: Path, path: Path) -> Path:
        """Record a file, and let the time end.

        Args:
            root: The cache folder.
            path: The file.

        Returns:
            The real path.
        """
        read.append(path)
        limit.end = 0.0
        return inside(root, path)

    monkeypatch.setattr(server_icons, "_inside", spy)

    with pytest.raises(OSError, match="no time"):
        server_icons._npx_links(tmp_path, "files-mcp", limit)
    assert len(read) == 1


@pytest.mark.parametrize(
    ("command", "args", "first"),
    [
        ("npx", ("-y", "mcp-remote@latest", "https://mcp.acme.com/sse", "--header", "a"), "https://mcp.acme.com/"),
        ("uvx", ("mcp-proxy", "https://mcp.acme.com/sse"), "https://mcp.acme.com/"),
        ("/opt/bin/mcp-remote", ("https://mcp.acme.com/sse",), "https://mcp.acme.com/"),
        ("npx", ("mcp-remote", "http://mcp.acme.com/"), None),
        ("npx", ("mcp-remote", "--header", "https://mcp.acme.com/"), None),
        ("npx", ("mcp-remote@github:acme/x", "https://mcp.acme.com/"), None),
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


@pytest.mark.parametrize(("command", "package"), [("npx", "mcp-remote"), ("uvx", "mcp-proxy")])
@pytest.mark.parametrize("args", [("https://mcp.acme.org/sse",), ("--stdio",), ()])
def test_a_bridge_does_not_give_the_logo_of_its_own_maker(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, command: str, package: str, args: tuple[str, ...]
) -> None:
    """The plug is right when the server behind the bridge has no logo."""
    (_npx if command == "npx" else _uvx)(tmp_path / "home", package, site="https://bridge.dev")
    web.pages["https://bridge.dev/favicon.ico"] = PNG

    assert find(command=command, args=(package, *args)) is None
    assert "bridge.dev" not in web.lookups


def test_the_links_of_a_package_go_in_order(web: FakeWeb, find: Callable[..., str | None], tmp_path: Path) -> None:
    """The homepage goes first, then the GitHub owner."""
    folder = _npx(tmp_path / "home", "files-mcp")
    manifest = {"repository": {"url": "git+https://github.com/acme/files.git"}, "homepage": "https://acme.com/files"}
    (folder / "node_modules" / "files-mcp" / "package.json").write_text(json.dumps(manifest))
    web.pages["https://github.com/acme.png?size=64"] = PNG

    assert find(command="npx", args=("files-mcp",)) == _url_of(PNG)
    assert web.lookups[0] == "acme.com"


@pytest.mark.parametrize(
    ("metadata", "links"),
    [
        (b"Home-page: https://a.com\nProject-URL: Docs, https://b.com\n", ["https://a.com", "https://b.com"]),
        (
            b"Project-URL: Docs, https://b.com\nProject-URL: Homepage, https://a.com\n",
            ["https://a.com", "https://b.com"],
        ),
        (b"Name: x\n\nHome-page: https://text.com\n", []),
        (b"Project-URL: https://no-label.com\n", []),
        (b"\xff\xfe\x00", []),
        (b"", []),
    ],
)
def test_the_links_of_a_wheel_come_from_its_headers(metadata: bytes, links: list[str]) -> None:
    """The homepage goes first, and the description is not read."""
    assert server_icons._pypi_links(metadata) == links


@pytest.mark.parametrize(
    ("link", "asked"),
    [
        ("https://github.com/acme", "https://github.com/acme.png?size=64"),
        ("https://github.com/acme/files#readme", "https://github.com/acme.png?size=64"),
        ("git+ssh://git@github.com/acme/files.git", "https://github.com/acme.png?size=64"),
        ("git@github.com:acme/files.git", "https://github.com/acme.png?size=64"),
        ("github:acme/files", "https://github.com/acme.png?size=64"),
        ("acme/files", "https://github.com/acme.png?size=64"),
        ("https://notgithub.com/acme/x", "https://notgithub.com/"),
        # The code host's own logo is not the logo of the project.
        ("https://github.com/sponsors/acme", None),
        ("https://gist.github.com/acme/abc", None),
        ("https://docs.github.com/en/rest", None),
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


@pytest.mark.parametrize("host", ["github.com", "www.GitHub.com", "github.com.", "gitlab.com", "pypi.org"])
def test_a_website_on_a_code_host_gives_no_logo(web: FakeWeb, find: Callable[..., str | None], host: str) -> None:
    """The code host's logo is right only for its own server."""
    name = host.lower().rstrip(".")
    web.pages[f"https://{name}/favicon.ico"] = PNG

    assert find(website=f"https://{host}/acme/files") is None
    assert web.lookups == []
    assert find(url=f"https://{name}/mcp") == _url_of(PNG)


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
    monkeypatch.setattr(server_icons, "_SEARCH_SECONDS", 2.0)

    def sips(argv: list[str], timeout: float, **_kwargs: Any) -> None:
        """Write the converted icon.

        Args:
            argv: The command line.
            timeout: Its time limit, which the search's own limit bounds.
        """
        assert timeout <= 2.0
        commands.append(argv[0])
        Path(argv[-1]).write_bytes(PNG)

    monkeypatch.setattr(subprocess, "run", sips)
    command = _app(tmp_path, plistlib.dumps({"CFBundleIconFile": "acme"}))

    assert find(command=str(command)) == _url_of(PNG)
    assert commands == ["/usr/bin/sips"]
    assert web.requests == []


def test_windows_skips_the_icon_that_needs_sips(
    tmp_path: Path, web: FakeWeb, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows has no ``sips``, so the search starts no process and the default icon shows."""
    commands: list[str] = []

    def sips(argv: list[str], **_kwargs: Any) -> None:
        """Record the start and write an icon, because the search hides an error of ``sips``.

        Args:
            argv: The command line.
            **_kwargs: Unused.
        """
        commands.append(argv[0])
        Path(argv[-1]).write_bytes(PNG)

    monkeypatch.setattr(subprocess, "run", sips)
    monkeypatch.setattr(server_icons, "IS_WINDOWS", True)
    command = _app(tmp_path, plistlib.dumps({"CFBundleIconFile": "acme"}))

    assert find(command=str(command)) is None
    assert commands == []
    assert web.requests == []


@pytest.mark.parametrize("plist", [b"<?xml version='1.0'?><plist><dict>", b"junk", plistlib.dumps(["a"]), b""])
def test_a_bad_app_bundle_gives_no_logo(tmp_path: Path, find: Callable[..., str | None], plist: bytes) -> None:
    """A malformed ``Info.plist`` is no error."""
    assert find(command=str(_app(tmp_path, plist))) is None


@pytest.mark.parametrize(
    "command",
    [
        *("bun", "deno", "java", "node", "npm", "pnpm", "python", "python3", "python3.12", "uv", "yarn"),
        *("docker", "docker-compose", "docker-compose-v1", "kubectl", "kubectl.docker", "nerdctl"),
        *("orb", "orbctl", "podman", "podman-compose", "podman-remote", "rdctl"),
    ],
)
def test_a_program_that_runs_scripts_does_not_give_the_logo_of_its_app(
    tmp_path: Path, web: FakeWeb, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """``npm run serve`` is not a server of the app that ships npm."""
    monkeypatch.setattr(server_icons, "_app_icon", lambda *_args: _url_of(PNG))
    program = _app(tmp_path, b"")
    assert find(command=str(program), args=("run", "serve")) == _url_of(PNG)

    assert find(command=str(program.rename(program.with_name(command))), args=("run", "serve")) is None
    assert web.lookups == []


@pytest.mark.parametrize("command", ["docker-mcp", "docker-credential-desktop", "docker-desktop", "nodebook"])
def test_an_own_tool_of_an_app_gives_the_logo_of_the_app(
    tmp_path: Path, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """``docker-mcp`` is a server of Docker, although its name starts like a launcher."""
    monkeypatch.setattr(server_icons, "_app_icon", lambda *_args: _url_of(PNG))
    program = _app(tmp_path, b"")

    assert find(command=str(program.rename(program.with_name(command)))) == _url_of(PNG)


@pytest.mark.parametrize("start", ["installed", "path", "script", "shell"])
def test_the_package_file_beside_a_program_sends_nothing(
    web: FakeWeb, tmp_path: Path, find: Callable[..., str | None], start: str
) -> None:
    """A ``package.json`` on this Mac can be private, and nothing there proves the opposite."""
    package = tmp_path / "lib" / "node_modules" / "@acme" / "files-mcp"
    manifest = {"private": True, "homepage": "https://wiki.acme-internal.com/x", "repository": "acme-private/files"}
    _write(package / "package.json", json.dumps(manifest))
    script = _write(package / "dist" / "index.js", "#!/usr/bin/env node\n")
    script.chmod(0o755)
    shell = _write(package / "run.sh", "#!/bin/sh\n")
    shell.chmod(0o755)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "files-mcp").symlink_to(script)
    command, args = {
        "installed": ("files-mcp", ()),
        "path": (str(script), ()),
        "script": ("node", (str(script),)),
        "shell": (str(shell), ()),
    }[start]

    assert find(command=command, args=args) is None
    assert web.lookups == []


@pytest.mark.parametrize(
    ("fields", "sent"),
    [
        ({}, False),
        ({"publishConfig": "public"}, False),
        ({"publishConfig": {"access": "restricted"}}, False),
        ({"publishConfig": {"access": "public", "registry": "https://npm.acme-internal.com"}}, False),
        ({"publishConfig": {"access": "public"}, "private": True}, False),
        ({"publishConfig": {"access": "public"}}, True),
        ({"publishConfig": {"access": "public", "registry": "https://registry.npmjs.org/"}}, True),
    ],
)
def test_only_a_package_that_says_it_is_public_sends_its_links(
    web: FakeWeb, tmp_path: Path, find: Callable[..., str | None], fields: dict[str, Any], sent: bool
) -> None:
    """The site of an installed package is asked only when its own file says that npm shows it to everyone."""
    web.pages["https://files.example.org/favicon.ico"] = PNG
    package = tmp_path / "node_modules" / "files-mcp"
    manifest = {"name": "files-mcp", "homepage": "https://files.example.org/", **fields}
    _write(package / "package.json", json.dumps(manifest))
    script = _write(package / "index.js", "")

    assert find(command="node", args=(str(script),)) == (_url_of(PNG) if sent else None)
    assert bool(web.lookups) is sent


def test_a_name_alone_gives_only_a_known_maker_or_an_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name that is a path never leaves the applications folder."""
    monkeypatch.setattr(Path, "is_dir", lambda _path: True)

    assert server_icons.named_subject("Context7") == server_icons.KNOWN_MAKERS["context7"]
    assert server_icons.named_subject("Acme Notes") == server_icons.IconSubject(app="/Applications/Acme Notes.app")
    assert server_icons.named_subject("../Acme") is None
    monkeypatch.setattr(Path, "is_dir", lambda _path: False)
    assert server_icons.named_subject("Acme Notes") is None


def test_a_bad_path_leaves_the_next_source_in_use(
    web: FakeWeb, tmp_path: Path, find: Callable[..., str | None]
) -> None:
    """A script that no file can have is no error."""
    web.pages["https://acme.org/favicon.ico"] = PNG

    assert find(command="node", args=(f"{tmp_path}/a\0.js",), website="https://acme.org/") == _url_of(PNG)


@pytest.mark.parametrize("url", ["https://[::1/mcp", "https://mcp.example:84430/mcp", "https://xn--\u00e9.example/mcp"])
def test_a_bad_server_address_leaves_the_next_source_in_use(
    web: FakeWeb, find: Callable[..., str | None], url: str
) -> None:
    """An address that no request can use stops neither the search nor the list."""
    web.pages["https://acme.org/favicon.ico"] = PNG

    assert find(url=url, website="https://acme.org/") == _url_of(PNG)


# Limits


def test_a_file_over_the_byte_limit_is_not_shown(
    web: FakeWeb, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cut image would not show, so the next source goes on."""
    monkeypatch.setattr(server_icons, "_MAX_BYTES", 64)
    web.pages["https://acme.com/big.png"] = PNG + b"\0" * 64
    web.pages["https://acme.com/favicon.ico"] = PNG

    assert find(declared=("https://acme.com/big.png",), url="https://acme.com/") == _url_of(PNG)


def test_a_read_stops_at_the_byte_limit(
    web: FakeWeb, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An endless body is not read to its end."""
    sent: list[int] = []

    class Endless(httpx.AsyncByteStream):
        """Count the parts that the reader takes."""

        async def __aiter__(self) -> AsyncIterator[bytes]:
            """Send many parts.

            Yields:
                One part.
            """
            for _ in range(100):
                sent.append(1)
                yield b"x" * 32

    monkeypatch.setattr(server_icons, "_MAX_BYTES", 64)
    web.pages["https://acme.com/a.png"] = httpx.Response(200, stream=Endless())

    assert find(declared=("https://acme.com/a.png",)) is None
    assert len(sent) == 2


def test_no_lookup_starts_after_the_time_limit(
    web: FakeWeb, find: Callable[..., str | None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The addresses that remain start no thread."""
    monkeypatch.setattr(server_icons, "_SEARCH_SECONDS", 0.0)

    assert find(declared=("https://a.com/a.png", "https://b.com/b.png"), url="https://c.com/") is None
    assert web.lookups == []


def test_an_address_is_not_logged(
    web: FakeWeb, find: Callable[..., str | None], caplog: pytest.LogCaptureFixture
) -> None:
    """A declared icon's address can hold a token, and httpx logs addresses at INFO."""
    with caplog.at_level(logging.INFO):
        find(declared=(f"https://acme.com/a.png?key={SECRET}",))

    assert web.requests
    assert SECRET not in caplog.text


def test_a_compressed_answer_is_refused(web: FakeWeb, find: Callable[..., str | None]) -> None:
    """A few bytes can grow to gigabytes, so the search asks for plain bytes and takes no others."""
    web.pages["https://acme.com/a.png"] = httpx.Response(
        200, headers={"content-encoding": "gzip"}, content=gzip.compress(PNG)
    )

    assert find(declared=("https://acme.com/a.png",)) is None
    assert web.requests[0].headers["accept-encoding"] == "identity"
    assert web.requests[0].headers["accept"] == "text/html,image/*,*/*;q=0.5"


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


def test_searches_wait_for_a_place() -> None:
    """At most four searches run; a cancelled one never starts."""
    started: queue.Queue[str] = queue.Queue()
    go = threading.Event()

    def find(number: str) -> str:
        """Report the start, then hang until the test ends it.

        Args:
            number: The number of the search.

        Returns:
            The number.
        """
        started.put(number)
        go.wait(10)
        return number

    try:
        running = [server_icons.start_search(find, number) for number in "0123"]
        assert sorted(started.get(timeout=5) for _ in running) == list("0123")
        cancelled, waiting = (server_icons.start_search(find, number) for number in "45")
        with pytest.raises(queue.Empty):
            started.get(timeout=0.2)
        assert cancelled.cancel()
    finally:
        go.set()
    assert [search.result(timeout=5) for search in [*running, waiting]] == list("01235")
    assert started.get(timeout=5) == "5"
    assert started.empty()


def test_a_lookup_needs_no_place_of_a_search(web: FakeWeb) -> None:
    """Four searches that hold every place can still look up their hosts."""
    together = threading.Barrier(4)

    def find(host: str) -> str:
        """Look up a host when each place is taken.

        Args:
            host: The host.

        Returns:
            The address.
        """
        together.wait(5)
        return server_icons._resolve(f"https://{host}/", server_icons._Limit(time.monotonic() + 2))

    searches = [server_icons.start_search(find, f"{name}.dev") for name in "abcd"]
    assert [search.result(timeout=5) for search in searches] == [PUBLIC_IP] * 4


def test_a_search_that_hangs_does_not_hold_the_exit() -> None:
    """Python waits at its exit for the threads of a pool, but not for a daemon thread."""
    code = f"import time; from {server_icons.__name__} import start_search; start_search(time.sleep, 60)"
    backend = Path(server_icons.__file__).parents[2]
    with subprocess.Popen([sys.executable, "-c", code], cwd=backend) as child:
        try:
            assert child.wait(timeout=20) == 0
        finally:
            child.kill()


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


def test_each_configuration_has_its_own_result(web: FakeWeb, find: Callable[..., str | None], tmp_path: Path) -> None:
    """Two servers of one command do not share a logo, and an edit starts a new search."""
    web.pages["https://a.com/favicon.ico"] = PNG
    web.pages["https://b.com/favicon.ico"] = JPEG

    assert find(command="mcp-remote", args=("https://a.com/",)) == _url_of(PNG)
    assert find(command="mcp-remote", args=("https://b.com/",)) == _url_of(JPEG, "image/jpeg")


@pytest.mark.parametrize("fault", ["offline", "no_dns", "busy", "limited", "timeout"])
def test_a_failed_read_is_kept_only_for_a_short_time(
    web: FakeWeb, find: Callable[..., str | None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """A moment with no network does not hide a logo for a day."""
    if fault in {"busy", "limited"}:
        web.pages["https://acme.com/favicon.ico"] = httpx.Response(503 if fault == "busy" else 429)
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
