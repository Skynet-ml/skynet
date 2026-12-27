"""Check what a chat sandbox may reach at each network level (SKY-1408)."""

from __future__ import annotations

import ipaddress
import time

import pytest

from ...sandbox.capabilities import VERCEL_CAPABILITIES, validate_spec
from ...sandbox.environment import NetworkPolicy
from ...sandbox.resources import SandboxSpec
from ..agents.chat_network import (
    BLOCKED_SUBNETS,
    PACKAGE_MANAGER_HOSTS,
    NetworkLevel,
    NetworkSecret,
    clean_network_host,
    header_is_usable,
    host_is_listed,
    network_note,
    network_policy,
    removes_access,
    secret_host_problem,
)

CLOSED = NetworkPolicy(disabled=True)


def check_at_provider(policy: NetworkPolicy) -> None:
    """Fail when the provider would refuse the policy.

    Args:
        policy: The policy.
    """
    spec = SandboxSpec(
        lifetime_seconds=60,
        network_disabled=policy.disabled,
        allowed_hosts=policy.allowed_hosts,
        inject_headers=policy.inject_headers,
    )
    validate_spec(spec, VERCEL_CAPABILITIES)


def reaches(policy: NetworkPolicy, host: str) -> bool:
    """Tell whether a policy lets a host pass, as the provider's firewall does.

    Args:
        policy: The policy.
        host: The TLS server name.

    Returns:
        Whether the firewall lets it pass.
    """
    return not policy.disabled and (not policy.allowed_hosts or host_is_listed(host, policy.allowed_hosts))


@pytest.mark.parametrize(
    ("level", "hosts", "packages", "passes", "blocked"),
    [
        ("none", ["api.example.com"], True, [], ["api.example.com", "pypi.org", "example.org"]),
        ("limited", [], True, ["pypi.org", "files.pythonhosted.org", "registry.npmjs.org"], ["example.org"]),
        ("limited", [], False, [], ["pypi.org", "registry.npmjs.org", "example.org"]),
        ("limited", ["api.example.com"], False, ["api.example.com"], ["example.com", "a.api.example.com", "pypi.org"]),
        ("limited", ["*.example.com"], False, ["a.example.com", "a.b.example.com"], ["example.com", "badexample.com"]),
        ("limited", ["API.Example.com."], True, ["api.example.com", "pypi.org"], ["www.example.com"]),
        ("limited", ["re:.*", "10.0.0.1", "db.internal"], False, [], ["10.0.0.1", "db.internal", "example.org"]),
        ("full", [], False, ["example.org", "pypi.org"], []),
        ("full", ["api.example.com"], True, ["example.org"], []),
    ],
)
def test_levels(level: NetworkLevel, hosts: list[str], packages: bool, passes: list[str], blocked: list[str]) -> None:
    """Check each level with the user's hosts and the package list on and off."""
    policy = network_policy(level, hosts, packages)
    check_at_provider(policy)
    assert [host for host in passes if not reaches(policy, host)] == []
    assert [host for host in blocked if reaches(policy, host)] == []


def test_limited_without_a_host_is_closed_and_never_open() -> None:
    """Check that an empty list does not become the provider's open network."""
    assert network_policy("limited", [], False) == CLOSED
    assert network_policy("limited", ["127.0.0.1"], False) == CLOSED


def test_the_package_list_holds_only_clean_public_hosts() -> None:
    """Check that no entry of the fixed list is dropped or repeated."""
    assert [clean_network_host(host) for host in PACKAGE_MANAGER_HOSTS] == list(PACKAGE_MANAGER_HOSTS)
    assert len(set(PACKAGE_MANAGER_HOSTS)) == len(PACKAGE_MANAGER_HOSTS)


@pytest.mark.parametrize(
    "entry",
    [
        "",
        "*",
        "*.*.com",
        "a.*.com",
        "example.com:8443",
        "https://example.com",
        "example.com/path",
        "user@example.com",
        "re:.*",
        "localhost",
        "app.localhost",
        "printer.local",
        "metadata.google.internal",
        "nas.home.arpa",
        "127.0.0.1",
        "169.254.169.254",
        "2130706433",
        "0x7f000001",
        "0177.0.0.1",
        "127.1",
        "10.0.0.1.",
        "[::1]",
        "::1",
        "fe80::1",
        "2606:4700::1111",
        "[2606:4700::1111]",
        "::ffff:169.254.169.254",
        "::ffff:a9fe:a9fe",
        "exa mple.com",
        "example.com\n.",
    ],
)
def test_an_address_or_a_private_name_is_no_host(entry: str) -> None:
    """Check that the list takes public names only."""
    with pytest.raises(ValueError):
        clean_network_host(entry)


@pytest.mark.parametrize(
    "address",
    [
        "0.0.0.0",
        "10.1.2.3",
        "100.64.0.1",
        "127.0.0.1",
        "169.254.169.254",
        "172.16.0.1",
        "192.168.1.1",
        "198.18.0.1",
        "224.0.0.1",
        "255.255.255.255",
    ],
)
def test_private_and_metadata_addresses_are_in_the_blocked_ranges(address: str) -> None:
    """Check the ranges that every level denies."""
    networks = [ipaddress.IPv4Network(subnet) for subnet in BLOCKED_SUBNETS]
    assert any(ipaddress.IPv4Address(address) in network for network in networks)
    assert not any(ipaddress.IPv4Address("8.8.8.8") in network for network in networks)


@pytest.mark.parametrize("subnet", BLOCKED_SUBNETS)
def test_every_blocked_range_is_ipv4(subnet: str) -> None:
    """Vercel answers HTTP 400 to a policy with an IPv6 range, and then no chat sandbox starts."""
    assert "/" in subnet
    assert str(ipaddress.IPv4Network(subnet)) == subnet


def test_a_stored_ipv6_address_never_reaches_the_firewall() -> None:
    """An old list can hold an entry that nobody checked, and one refused entry would stop the box."""
    addresses = ["::1", "2606:4700::1111", "[2606:4700::1111]", "::ffff:169.254.169.254"]
    assert network_policy("limited", addresses, False) == CLOSED
    assert network_policy("limited", [*addresses, "example.com"], False).allowed_hosts == ("example.com",)


@pytest.mark.parametrize(
    ("host", "problem"),
    [
        ("api.example.com", None),
        ("API.Example.com.", None),
        ("*.example.com", "wildcard"),
        ("10.0.0.1", "invalid"),
        ("example.com:443", "invalid"),
        ("github.com", "reserved"),
        ("api.github.com", "reserved"),
        ("GitHub.com.", "reserved"),
        ("pypi.org", "reserved"),
        ("registry.npmjs.org", "reserved"),
        ("ghcr.io", "reserved"),
        ("upload.pypi.org", "reserved"),
        ("openrouter.ai", "reserved"),
        ("api.together.ai", "reserved"),
        ("api.together.xyz", "reserved"),
        ("api.openai.com", "reserved"),
        ("api.anthropic.com", "reserved"),
        ("my.openai.azure.com", "reserved"),
        ("bedrock-runtime.us-east-1.amazonaws.com", "reserved"),
        ("bedrock-runtime.us-east-1.api.aws", "reserved"),
        ("us-central1-aiplatform.googleapis.com", "reserved"),
    ],
)
def test_the_hosts_of_a_network_secret(host: str, problem: str | None) -> None:
    """Check that GitHub, registries and model providers never get a user's header."""
    assert secret_host_problem(host) == problem


@pytest.mark.parametrize(
    ("name", "value", "usable"),
    [
        ("Authorization", "Bearer abc", True),
        ("X-Api-Key", "abc", True),
        ("Host", "evil.example.com", False),
        ("transfer-encoding", "chunked", False),
        ("X Key", "abc", False),
        ("X-Key:", "abc", False),
        ("", "abc", False),
        ("X-Key", "a\r\nHost: evil.example.com", False),
        ("X-Key", "abc\n", False),
        ("X-Key", "סוד", False),
        ("X-Key", " abc", False),
        ("X-Key\n", "abc", False),
        ("Host\n", "evil.example.com", False),
    ],
)
def test_usable_headers(name: str, value: str, usable: bool) -> None:
    """Check that no header can change the route or split the request."""
    assert header_is_usable(name, value) is usable


def test_a_secret_goes_only_to_its_own_open_host() -> None:
    """Check that the header needs an open host, names it, and opens nothing."""
    secret = NetworkSecret("KEY", "X-Key", ("api.example.com", "pypi.org"), "hidden-value")
    assert network_policy("none", ["api.example.com"], True, [secret]) == CLOSED
    assert network_policy("limited", ["other.example.com"], True, [secret]).inject_headers == {}
    rule = {"api.example.com": {"/": {"Host": "api.example.com", "X-Key": "hidden-value"}}}
    for level, hosts in (("limited", ["api.example.com"]), ("limited", ["*.example.com"]), ("full", [])):
        policy = network_policy(level, hosts, True, [secret])
        check_at_provider(policy)
        assert policy.inject_headers == rule
        assert "hidden-value" not in repr(policy) + repr(secret)
        # A redirect target, a subdomain or another name of the same server has no rule.
        assert set(policy.inject_headers) == {"api.example.com"}
    assert not reaches(network_policy("limited", ["api.example.com"], False, [secret]), "pypi.org")


def test_two_secrets_share_a_host() -> None:
    """Check that a second header does not replace the first."""
    secrets = [NetworkSecret(name, f"X-{name}", ("api.example.com",), name) for name in ("ONE", "TWO")]
    rules = network_policy("full", [], False, secrets).inject_headers["api.example.com"]["/"]
    assert rules == {"Host": "api.example.com", "X-ONE": "ONE", "X-TWO": "TWO"}


LIMITED = network_policy("limited", ["api.example.com"], True)


@pytest.mark.parametrize(
    ("command", "output", "policy", "note"),
    [
        (
            "curl https://evil.example.org",
            "curl: (35) Recv failure: Connection reset by peer",
            LIMITED,
            "Host not allowed: evil.example.org.",
        ),
        ("npm i", "npm error code ENOTFOUND evil.example.org", LIMITED, "Host not allowed: evil.example.org."),
        ("curl https://pypi.org", "curl: (28) Connection timed out", LIMITED, None),
        ("curl http://pypi.org", "curl: (28) Connection timed out", LIMITED, "Only HTTPS works"),
        (
            "docker build .",
            "#5 3.1 Err:1 http://deb.debian.org/debian trixie InRelease\n#5 3.1   Connection failed [IP: 1.2.3.4 80]\n",
            LIMITED,
            "copy this sandbox's /etc/ssl/certs/ca-certificates.crt into the build context",
        ),
        (
            "curl https://pypi.org",
            "curl: (6) Could not resolve host: pypi.org",
            CLOSED,
            "network of this environment is off",
        ),
        (
            "curl http://169.254.169.254/",
            "curl: (7) Failed to connect",
            network_policy("full", [], True),
            "Private addresses",
        ),
        ("curl https://evil.example.org", "hello", LIMITED, None),
        ("ls", "no such file", LIMITED, None),
    ],
)
def test_a_blocked_host_gets_a_clear_note(command: str, output: str, policy: NetworkPolicy, note: str | None) -> None:
    """Check that the agent learns which host the network blocked, and only then."""
    said = network_note(command, output, policy)
    assert said is None if note is None else note in (said or "")


@pytest.mark.parametrize("part", ["lookup", "ENOTFOUND", "lookup.", "a.a.a.", "x", "https://", "lookup x.example "])
def test_the_note_reads_hostile_output_in_a_short_time(part: str) -> None:
    """Check that output which the sandbox controls cannot keep the backend busy."""
    output = "could not resolve " + part * (400_000 // len(part))
    started = time.process_time()
    network_note(output, output, LIMITED)
    assert time.process_time() - started < 0.5


def test_the_note_finds_the_error_at_the_end_of_a_long_output() -> None:
    """Check that the limit on the output keeps its last part, where a command prints its error."""
    said = network_note("make", "x\n" * 200_000 + "curl: (6) Could not resolve host: evil.example.org", LIMITED)
    assert said is not None
    assert "evil.example.org" in said


@pytest.mark.parametrize(
    "hosts",
    [
        ("registry-1.docker.io", "auth.docker.io", "production.cloudfront.docker.com"),
        ("ghcr.io", "pkg-containers.githubusercontent.com"),
        ("mcr.microsoft.com", "eastus.data.mcr.microsoft.com"),
        ("gcr.io",),
        ("public.ecr.aws", "d2glxqk2uabbnd.cloudfront.net"),
        ("registry.gitlab.com", "gitlab.com", "cdn.registry.gitlab-static.net"),
        ("quay.io", "cdn01.quay.io"),
        ("registry.k8s.io", "cdn.registry.k8s.io", "us-east4-docker.pkg.dev"),
    ],
)
def test_a_registry_pulls_at_limited_and_gets_no_secret(hosts: tuple[str, ...]) -> None:
    """Check the hosts that a pull used on a real sandbox. Users can upload there, so no secret header may go to them."""
    policy = network_policy("limited", [], True, [NetworkSecret("KEY", "X-Key", hosts, "value")])
    assert [host for host in hosts if not reaches(policy, host)] == []
    assert policy.inject_headers == {}
    assert {secret_host_problem(host) for host in hosts} == {"reserved"}


@pytest.mark.parametrize(
    "host",
    [
        "other.cloudfront.net",
        "europe-docker.pkg.dev",
        "someone.gitlab.io",
        "any-bucket.s3.amazonaws.com",
        "x.execute-api.us-east-1.amazonaws.com",
        "s3.us-east-1.api.aws",
        "storage.googleapis.com",
    ],
)
def test_the_package_hosts_open_no_cloud_storage(host: str) -> None:
    """Check that the default list does not open a cloud host where anyone can own a bucket."""
    assert not host_is_listed(host, PACKAGE_MANAGER_HOSTS)


OPEN = NetworkPolicy(disabled=False)
SHUT = NetworkPolicy(disabled=True)


def _hosts(*hosts: str, **headers: str) -> NetworkPolicy:
    """Build rules for some hosts.

    Args:
        *hosts: The hosts.
        **headers: Headers that the firewall adds for the first host.

    Returns:
        The rules.
    """
    return NetworkPolicy(
        disabled=False, allowed_hosts=hosts, inject_headers={hosts[0]: {"/": headers}} if headers else {}
    )


@pytest.mark.parametrize(
    ("old", "new", "removes"),
    [
        (SHUT, OPEN, False),
        (SHUT, SHUT, False),
        (OPEN, OPEN, False),
        (OPEN, SHUT, True),
        (OPEN, _hosts("a.com"), True),
        (_hosts("a.com"), OPEN, False),
        (_hosts("a.com"), SHUT, True),
        (_hosts("a.com"), _hosts("b.com", "a.com"), False),
        (_hosts("a.com", "b.com"), _hosts("a.com"), True),
        (_hosts("x.a.com"), _hosts("*.a.com"), False),
        (_hosts("*.a.com"), _hosts("*.a.com", "b.com"), False),
        (_hosts("*.a.com"), _hosts("x.a.com"), True),
        (_hosts("a.com"), _hosts("a.com", Key="1"), False),
        (_hosts("a.com", Key="1"), _hosts("a.com"), True),
        (_hosts("a.com", Key="1"), _hosts("a.com", Key="2"), True),
        (_hosts("a.com", Key="1"), OPEN, True),
    ],
)
def test_which_changes_remove_access(old: NetworkPolicy, new: NetworkPolicy, removes: bool) -> None:
    """A host or a header that is gone needs a new box, and more access does not."""
    assert removes_access(old, new) is removes
