"""Find the addresses of this computer that a paired phone may connect to.

The choice is an allow list: a real Ethernet or Wi-Fi adapter with a private
IPv4 address, or the adapter of Tailscale. Everything else, such as a bridge
of containers, a virtual machine, another VPN or a mobile network, gives no
address. :func:`direct_addresses` is pure, so tests give it the adapters that
macOS, Windows and Linux report.
"""

from __future__ import annotations

import ctypes
import ipaddress
import re
import socket
import sys
from collections.abc import Iterable
from dataclasses import dataclass

import psutil

_LAN_NETWORKS = tuple(ipaddress.ip_network(text) for text in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_TAILSCALE_NETWORK = ipaddress.ip_network("100.64.0.0/10")
# Tailscale gives each computer an IPv6 address in this range, which is only its own.
_TAILSCALE_IPV6_NETWORK = ipaddress.ip_network("fd7a:115c:a1e0::/48")

# macOS calls each Ethernet and Wi-Fi adapter en<number>. Virtual ones have other names: bridge100, vmenet0,
# vmnet8, vboxnet0, feth0, utun3, ipsec0, ppp0, awdl0.
_MAC_LAN_NAME = re.compile(r"en\d+")
_MAC_TUNNEL_NAME = re.compile(r"utun\d+")
# Kernel and systemd names. docker0, br-1a2b, veth1a2b, virbr0, wg0, tun0 and wwan0 do not match.
_LINUX_LAN_NAME = re.compile(r"(en|eth|wl)[0-9a-z]+")
_LINUX_TAILSCALE_NAME = re.compile(r"tailscale\d+")
# A driver can say that it is hardware when it is not. These words are in the names of such drivers.
_WINDOWS_VIRTUAL = re.compile(r"virtual|vpn|loopback|tunnel|\btap\b|bridge", re.IGNORECASE)
# IF_TYPE_ETHERNET_CSMACD and IF_TYPE_IEEE80211. A mobile network is 243 or 244, and a tunnel is 53 or 131.
_WINDOWS_LAN_TYPES = frozenset({6, 71})
_WINDOWS_HARDWARE_FLAG = 0x01
# LOAD_LIBRARY_SEARCH_SYSTEM32: never load a file with this name from another folder.
_SYSTEM32_ONLY = 0x0800


@dataclass(frozen=True)
class Adapter:
    """One network adapter. Only Windows fills the last three fields."""

    name: str
    addresses: tuple[str, ...]
    description: str = ""
    interface_type: int = 0
    is_hardware: bool = False


def direct_addresses(adapters: Iterable[Adapter], platform: str) -> frozenset[str]:
    """Choose the addresses that the listener may use.

    Args:
        adapters: The adapters of this computer.
        platform: The value of ``sys.platform``.

    Returns:
        IPv4 addresses.
    """
    chosen: set[str] = set()
    for adapter in adapters:
        if _is_tailscale(adapter, platform):
            networks = (_TAILSCALE_NETWORK,)
        elif _is_lan(adapter, platform):
            networks = _LAN_NETWORKS
        else:
            continue
        for text in adapter.addresses:
            address = _parse(text)
            if address is not None and any(address in network for network in networks):
                chosen.add(str(address))
    return frozenset(chosen)


def current_addresses() -> frozenset[str]:
    """Read the addresses that the listener may use now.

    Returns:
        IPv4 addresses.
    """
    return direct_addresses(list_adapters(), sys.platform)


def is_private_caller(caller: str, reached: str) -> bool:
    """Tell if a caller is in the network of the address that it reached.

    A router can send callers from the internet to a private address. A provider can use the range of Tailscale for its
    own customers, so a caller from this range counts only on the address of Tailscale.

    Args:
        caller: The address of the caller.
        reached: The address of this computer that the caller reached.

    Returns:
        ``True`` when both are in Tailscale, or both in a home or company network.
    """
    source, target = _parse(caller), _parse(reached)
    if source is None or target is None:
        return False
    if target in _TAILSCALE_NETWORK:
        return source in _TAILSCALE_NETWORK
    return all(any(address in network for network in _LAN_NETWORKS) for address in (source, target))


def list_adapters() -> list[Adapter]:
    """Read the adapters from the system.

    Returns:
        Each adapter with its IPv4 and IPv6 addresses.
    """
    adapters = []
    for name, entries in psutil.net_if_addrs().items():
        addresses = tuple(entry.address for entry in entries if entry.family in (socket.AF_INET, socket.AF_INET6))
        row = _windows_row(name) if sys.platform == "win32" else None
        if row is None:
            adapters.append(Adapter(name, addresses))
        else:
            is_hardware = bool(row.flags & _WINDOWS_HARDWARE_FLAG)
            adapters.append(Adapter(name, addresses, row.description, row.interface_type, is_hardware))
    return adapters


def _parse(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Read an address, without the adapter name that can follow ``%``.

    Args:
        text: The address from the system.

    Returns:
        The address, or ``None`` when the text is not one.
    """
    try:
        return ipaddress.ip_address(text.partition("%")[0])
    except ValueError:
        return None


def _is_tailscale(adapter: Adapter, platform: str) -> bool:
    """Tell if Tailscale made this adapter.

    On macOS each VPN has a name such as ``utun4``, so there the IPv6 address
    of Tailscale must be on the same adapter.

    Args:
        adapter: The adapter.
        platform: The value of ``sys.platform``.

    Returns:
        ``True`` for the adapter of Tailscale.
    """
    if platform == "darwin":
        return _MAC_TUNNEL_NAME.fullmatch(adapter.name) is not None and any(
            address in _TAILSCALE_IPV6_NETWORK for address in map(_parse, adapter.addresses) if address is not None
        )
    if platform == "win32":
        # The person can change the name of an adapter, but not this text of the driver.
        return adapter.description.startswith("Tailscale")
    return _LINUX_TAILSCALE_NAME.fullmatch(adapter.name) is not None


def _is_lan(adapter: Adapter, platform: str) -> bool:
    """Tell if this is a real Ethernet or Wi-Fi adapter.

    Args:
        adapter: The adapter.
        platform: The value of ``sys.platform``.

    Returns:
        ``True`` for a real adapter.
    """
    if platform == "win32":
        return (
            adapter.is_hardware
            and adapter.interface_type in _WINDOWS_LAN_TYPES
            and _WINDOWS_VIRTUAL.search(adapter.description) is None
        )
    pattern = _MAC_LAN_NAME if platform == "darwin" else _LINUX_LAN_NAME
    return pattern.fullmatch(adapter.name) is not None


class _WindowsRow(ctypes.Structure):
    """``MIB_IF_ROW2`` of ``netioapi.h``. ``WCHAR`` has 2 bytes there, so the texts are ``uint16`` arrays."""

    _fields_ = (
        ("luid", ctypes.c_uint64),
        ("index", ctypes.c_uint32),
        ("guid", ctypes.c_uint32 * 4),
        ("alias", ctypes.c_uint16 * 257),
        ("description_text", ctypes.c_uint16 * 257),
        ("physical_address_length", ctypes.c_uint32),
        ("physical_addresses", ctypes.c_uint8 * 64),
        ("mtu", ctypes.c_uint32),
        ("interface_type", ctypes.c_uint32),
        # Tunnel type, medium, physical medium, access type and direction.
        ("kinds", ctypes.c_uint32 * 5),
        ("flags", ctypes.c_uint8),
        # Three states, the network GUID and the connection type.
        ("states", ctypes.c_uint32 * 8),
        # Two link speeds and 18 counters.
        ("counters", ctypes.c_uint64 * 20),
    )

    @property
    def description(self) -> str:
        """Return the name that the driver gives the adapter."""
        return bytes(self.description_text).decode("utf-16-le", "replace").partition("\0")[0]


def _windows_row(name: str) -> _WindowsRow | None:
    """Ask Windows about one adapter. Its name alone does not tell if it is real.

    Args:
        name: The name that the person sees, such as ``Wi-Fi``.

    Returns:
        The row, or ``None`` when Windows does not know the adapter.
    """
    library = ctypes.WinDLL("iphlpapi.dll", winmode=_SYSTEM32_ONLY)  # ty: ignore[missing-attribute]
    row = _WindowsRow()
    luid = ctypes.c_uint64()
    if library.ConvertInterfaceAliasToLuid(ctypes.c_wchar_p(name), ctypes.byref(luid)) != 0:
        return None
    row.luid = luid.value
    return row if library.GetIfEntry2(ctypes.byref(row)) == 0 else None
