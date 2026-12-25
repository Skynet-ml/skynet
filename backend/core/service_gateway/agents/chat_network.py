"""What a chat sandbox may reach: the network levels, the package hosts and the secret headers (SKY-1408).

One function turns an environment's settings into the policy that the
provider's firewall applies, so a new sandbox, a replaced one and an open one
get the same rules. The provider matches the TLS server name, so a plain HTTP
request passes only at Full.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, get_args
from urllib.parse import urlsplit

from ...billing.byok_upstreams import UPSTREAMS
from ...models.blackbox import clean_secret_host, secret_host_matches
from ...sandbox.environment import NetworkPolicy

NetworkLevel = Literal["none", "limited", "full"]
NETWORK_LEVELS: tuple[NetworkLevel, ...] = get_args(NetworkLevel)
# The level of a new environment, and of the default one that the user did not edit yet. To close the
# network of new environments, change this one line.
DEFAULT_NETWORK_LEVEL: NetworkLevel = "limited"

# Skynet's own copy, started from the public list of Claude's cloud environments. A user turns the whole
# list on or off; a host that is not here goes into the environment's own list.
_GITHUB_HOSTS = (
    "github.com",
    "*.github.com",
    "*.githubusercontent.com",
    "ghcr.io",
)
# A pull goes from the registry to the host that signs in and to the host that serves the layers. Each entry is one
# exact host: any customer of a cloud can serve files below "*.cloudfront.net" or "*.pkg.dev".
_CONTAINER_HOSTS = (
    "auth.docker.io",
    "cdn.registry.gitlab-static.net",
    "cdn.registry.k8s.io",
    "cdn01.quay.io",
    "d2glxqk2uabbnd.cloudfront.net",
    "download.docker.com",
    "gcr.io",
    "*.gcr.io",
    "gitlab.com",
    "hub.docker.com",
    "index.docker.io",
    "mcr.microsoft.com",
    "*.data.mcr.microsoft.com",
    "production.cloudflare.docker.com",
    "production.cloudfront.docker.com",
    "public.ecr.aws",
    "quay.io",
    "registry-1.docker.io",
    "registry.gitlab.com",
    "registry.k8s.io",
    "us-east4-docker.pkg.dev",
)
_REGISTRY_HOSTS = (
    "anaconda.org",
    "*.anaconda.org",
    "api.nuget.org",
    "archive.ubuntu.com",
    "binaries.prisma.sh",
    "cdn.cocoapods.org",
    "cdn.playwright.dev",
    "central.maven.org",
    "crates.io",
    "deb.debian.org",
    "deb.nodesource.com",
    "dl.google.com",
    "dl.k8s.io",
    "dl.yarnpkg.com",
    "downloads.gradle.org",
    "files.pythonhosted.org",
    "goproxy.io",
    "hackage.haskell.org",
    "hex.pm",
    "index.crates.io",
    "index.golang.org",
    "index.rubygems.org",
    "jsr.io",
    "maven.google.com",
    "nodejs.org",
    "npm.jsr.io",
    "packages.microsoft.com",
    "packagist.org",
    "pkgs.k8s.io",
    "plugins-artifacts.gradle.org",
    "plugins.gradle.org",
    "ports.ubuntu.com",
    "proxy.golang.org",
    "pub.dev",
    "pypi.org",
    "pypi.python.org",
    "registry.npmjs.org",
    "registry.yarnpkg.com",
    "repo.anaconda.com",
    "repo.hex.pm",
    "repo.maven.apache.org",
    "repo.packagist.org",
    "repo.spring.io",
    "repo1.maven.org",
    "rubygems.org",
    "security.debian.org",
    "security.ubuntu.com",
    "services.gradle.org",
    "static.crates.io",
    "static.rust-lang.org",
    "sum.golang.org",
    "test.pypi.org",
    "www.npmjs.com",
)
# Only the hosts that install a cloud SDK or tool. The API domains of the clouds stay out: anyone can own a bucket
# below them, so a wildcard would let code in the sandbox send data out.
_CLOUD_SDK_HOSTS = (
    "apt.releases.hashicorp.com",
    "awscli.amazonaws.com",
    "packages.cloud.google.com",
    "releases.hashicorp.com",
)
PACKAGE_MANAGER_HOSTS = (*_GITHUB_HOSTS, *_CONTAINER_HOSTS, *_REGISTRY_HOSTS, *_CLOUD_SDK_HOSTS)

# This stops a mistake of the user, who alone can save a network secret: at one of these hosts the header would let
# the agent act for the user at GitHub, publish a package or pay for a model call. It is no security boundary, because
# a user can name a proxy of any of them. The model hosts come from the code's own list of providers.
_NO_SECRET_HOSTS = (
    *_GITHUB_HOSTS,
    *_CONTAINER_HOSTS,
    *_REGISTRY_HOSTS,
    *(host for upstream in UPSTREAMS.values() if (host := urlsplit(upstream.base_url).hostname)),
    "api.together.xyz",
    "upload.pypi.org",
    "*.openai.com",
    "*.anthropic.com",
    "*.openai.azure.com",
    "*.services.ai.azure.com",
    "*.aiplatform.googleapis.com",
    "aiplatform.googleapis.com",
)
_MODEL_HOST = re.compile(r"bedrock[a-z-]*\..*\.(amazonaws\.com|api\.aws)|[a-z0-9-]+-aiplatform\.googleapis\.com")

# The firewall refuses a connection to these addresses also when an allowed name points to one.
# IPv4 only: Vercel refuses to start a box with an IPv6 range, and its boxes have no IPv6 route.
BLOCKED_SUBNETS = (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "224.0.0.0/4",
    "240.0.0.0/4",
)
_LOCAL_NAME = re.compile(r"(^|\.)(localhost|localdomain|local|internal|intranet|lan|home\.arpa)$")
# The last label of a public name is never a number, so this finds 10.0.0.1 and its short and hex forms.
_ADDRESS = re.compile(r"(^|\.)(\d+|0x[0-9a-f]*)$")

_HEADER_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,128}")
# The connection sets these. A second value would send the request to another site or split it in two.
_RESERVED_HEADERS = frozenset(
    {
        "connection",
        "content-length",
        "expect",
        "forwarded",
        "host",
        "keep-alive",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)

_URL = re.compile(r"\b(https?|wss?)://(?:[^\s/@\"'<>]*@)?([a-z0-9.-]+\.[a-z0-9-]+)", re.IGNORECASE)
_NAMED_HOST = re.compile(
    r"(?:resolve host:?|resolve address:?|connect to(?: host)?|connection to|ENOTFOUND|EAI_AGAIN|host=|hostname|"
    r"dial tcp:? lookup|unable to access|servername:?|ECONNRESET|lookup)\s*[\"'(]?([a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){1,9})",
    re.IGNORECASE,
)
_NETWORK_ERROR = re.compile(
    r"could not resolve|couldn't resolve|failed to resolve|name or service not known|"
    r"temporary failure in name resolution|nodename nor servname|no such host|ENOTFOUND|EAI_AGAIN|"
    r"ECONNRESET|ECONNREFUSED|ETIMEDOUT|connection (?:was )?(?:reset|refused|aborted|timed out|closed|failed)|"
    r"network is unreachable|failed to (?:connect|establish)|unable to (?:access|connect|establish)|"
    r"ssl_connect|ssl_error|SSLError|SSLEOFError|tls handshake|handshake failure|unexpected eof|"
    r"socket hang up|fetch failed|getaddrinfo|max retries exceeded|curl: \(\d+\)",
    re.IGNORECASE,
)
_MAX_NAMED = 5
# The sandbox controls the output. A command prints its error last, so the note reads only the end.
_NOTE_CHARS = 20_000


@dataclass(frozen=True)
class NetworkSecret:
    """A header that the firewall adds to the requests of one or more hosts. Its value never enters a sandbox."""

    name: str
    header: str
    hosts: tuple[str, ...]
    value: str = field(repr=False)


def clean_network_host(entry: str) -> str:
    """Check one host of an environment's list, and write it in its one form.

    Args:
        entry: An exact host, or ``*.`` and a suffix. The case and one last dot do not count.

    Returns:
        The lowercase host without the last dot.

    Raises:
        ValueError: For an address, a name of a private network, a port, a path or a regular expression.
    """
    host = clean_secret_host(entry)
    if host.startswith("re:") or _ADDRESS.search(host) or _LOCAL_NAME.search(host):
        raise ValueError(f"'{entry.strip()[:100]}' is not a public host name.")
    return host


def _public_hosts(entries: Iterable[str]) -> list[str]:
    """Keep the usable hosts of a stored list, which an older version may have checked less.

    Args:
        entries: The stored entries.

    Returns:
        The usable ones, without repeats.
    """
    hosts: dict[str, None] = {}
    for entry in entries:
        try:
            hosts[clean_network_host(entry)] = None
        except ValueError:
            continue
    return list(hosts)


def host_is_listed(host: str, entries: Iterable[str]) -> bool:
    """Say if a list covers a host.

    Args:
        host: The clean host.
        entries: Clean exact hosts and ``*.`` patterns. A pattern does not cover its own suffix.

    Returns:
        Whether an entry covers the host.
    """
    return any(secret_host_matches(host, entry) for entry in entries)


def secret_host_problem(host: str) -> str | None:
    """Say why a network secret cannot go to a host.

    Args:
        host: The host as the user wrote it.

    Returns:
        ``wildcard``, ``invalid`` or ``reserved``, or None when it can.
    """
    try:
        clean = clean_network_host(host)
    except ValueError:
        return "invalid"
    if clean.startswith("*."):
        return "wildcard"
    return "reserved" if host_is_listed(clean, _NO_SECRET_HOSTS) or _MODEL_HOST.fullmatch(clean) else None


def header_is_usable(name: str, value: str) -> bool:
    """Say if the firewall can add this header.

    Args:
        name: The header's name.
        value: The header's full value.

    Returns:
        False for a name that the connection sets itself, and for a value that is not one line of ASCII.
    """
    return (
        bool(_HEADER_NAME.fullmatch(name))
        and name.lower() not in _RESERVED_HEADERS
        and value.isascii()
        and value.isprintable()
        and value == value.strip()
    )


def network_policy(
    level: NetworkLevel, hosts: Sequence[str], packages: bool, secrets: Sequence[NetworkSecret] = ()
) -> NetworkPolicy:
    """Make the firewall rules of an environment.

    A secret opens no host. Its header goes only to an exact host that the
    level and the list allow already. The rule also sets ``Host``, because the
    firewall reads the TLS name only, and a client could name another site there.

    Args:
        level: The network level.
        hosts: The user's own hosts; only Limited uses them.
        packages: Whether Limited also allows the package hosts.
        secrets: The user's network secrets.

    Returns:
        The policy. A Limited level with no host is closed, not open.
    """
    # A level that this server does not know must never open the network.
    if level not in ("limited", "full"):
        return NetworkPolicy(disabled=True)
    allowed: tuple[str, ...] = ()
    if level == "limited":
        allowed = tuple(sorted({*_public_hosts(hosts), *(PACKAGE_MANAGER_HOSTS if packages else ())}))
        if not allowed:
            return NetworkPolicy(disabled=True)
    headers: dict[str, Mapping[str, Mapping[str, str]]] = {}
    for secret in secrets:
        if not header_is_usable(secret.header, secret.value):
            continue
        for host in _public_hosts(secret.hosts):
            if secret_host_problem(host) or (allowed and not host_is_listed(host, allowed)):
                continue
            headers[host] = {"/": {**headers.get(host, {}).get("/", {"Host": host}), secret.header: secret.value}}
    if allowed:
        allowed = tuple(sorted({*allowed, *headers}))
    return NetworkPolicy(disabled=False, allowed_hosts=allowed, inject_headers=headers)


def _headers(policy: NetworkPolicy) -> set[tuple[str, str, str, str]]:
    """List the headers that the firewall adds, one entry for each host, path and name.

    Args:
        policy: The rules.

    Returns:
        The host, path, name and value of each header.
    """
    return {
        (host, path, name, value)
        for host, paths in policy.inject_headers.items()
        for path, headers in paths.items()
        for name, value in headers.items()
    }


def removes_access(old: NetworkPolicy, new: NetworkPolicy) -> bool:
    """Say if new rules take away something that the old ones allowed.

    The firewall checks only new connections. A connection that is open keeps the access of its first moment, so only
    the end of the sandbox removes it.

    Args:
        old: The rules that the sandbox had.
        new: The rules that it gets.

    Returns:
        True when a host or a secret header is gone.
    """
    if old.disabled:
        return False
    if new.disabled or not _headers(old) <= _headers(new):
        return True
    if not new.allowed_hosts:
        return False
    return not old.allowed_hosts or not all(
        host in new.allowed_hosts or host_is_listed(host, new.allowed_hosts) for host in old.allowed_hosts
    )


def network_note(command: str, output: str, policy: NetworkPolicy) -> str | None:
    """Explain a failed request that the firewall stopped.

    The firewall only drops the connection, so the client prints an error
    that does not name the reason.

    Args:
        command: The agent's command.
        output: What the command printed.
        policy: The rules that the sandbox has.

    Returns:
        A note for the agent, or None when no known host was blocked.
    """
    command, output = command[-_NOTE_CHARS:], output[-_NOTE_CHARS:]
    if not _NETWORK_ERROR.search(output):
        return None
    schemes: dict[str, set[str]] = {}
    for scheme, host in _URL.findall(f"{output}\n{command}"):
        schemes.setdefault(host.lower().rstrip("."), set()).add(scheme.lower())
    for host in _NAMED_HOST.findall(output):
        schemes.setdefault(host.lower().rstrip("."), set())
    private: list[str] = []
    blocked: list[str] = []
    plain: list[str] = []
    for host, used in schemes.items():
        try:
            clean_network_host(host)
        except ValueError:
            private.append(host)
            continue
        if policy.disabled or (policy.allowed_hosts and not host_is_listed(host, policy.allowed_hosts)):
            blocked.append(host)
        elif policy.allowed_hosts and used and used <= {"http", "ws"}:
            plain.append(host)
    notes = []
    if blocked:
        why = "The network of this environment is off." if policy.disabled else "It is not on this environment's list."
        notes.append(f"Host not allowed: {', '.join(blocked[:_MAX_NAMED])}. {why}")
    if private and not policy.disabled:
        notes.append(f"Private addresses are always blocked: {', '.join(private[:_MAX_NAMED])}.")
    if plain:
        notes.append(
            f"Only HTTPS works at this network level. Use https:// for {', '.join(plain[:_MAX_NAMED])}. "
            "For apt, also in a Docker build, change http:// to https:// in its sources first. If the base image has "
            "no CA certificates (ubuntu and debian have none), copy this sandbox's /etc/ssl/certs/ca-certificates.crt "
            "into the build context, and COPY it to the same path in the image before apt runs."
        )
    return " ".join(notes) or None
