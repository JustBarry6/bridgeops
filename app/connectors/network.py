"""Empêche un utilisateur de viser le réseau interne de BridgeOps (SSRF)."""

import ipaddress
import re
import socket

AZURE_BLOB_URL = re.compile(
    r"https://[a-z0-9]{3,24}(\.z\d+)?\.blob\.(core\.windows\.net|core\.usgovcloudapi\.net|core\.chinacloudapi\.cn"
    r"|storage\.azure\.net)(:443)?([/?]|$)"
)
# Une adresse IPv6 de cette plage en désigne une autre, en IPv4.
NAT64 = ipaddress.ip_network("64:ff9b::/96")


class AddressNotAllowedError(Exception):
    """L'adresse visée n'est pas publique."""


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in NAT64:
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


def resolve(host: str, port: int, allow_private: bool) -> list[str]:
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(sockaddr[0] for *_, sockaddr in found))
    if not allow_private and not all(is_public(address) for address in addresses):
        raise AddressNotAllowedError(f"{host} resolves to a non-public address")
    return addresses


def connect(host: str, port: int, timeout: float, allow_private: bool) -> socket.socket:
    """Ouvre une connexion. L'adresse vérifiée est celle qui est utilisée : le nom
    n'est pas résolu une deuxième fois, il pourrait alors répondre autre chose."""
    addresses = resolve(host, port, allow_private)
    last_error: OSError | None = None
    for address in addresses:
        try:
            return socket.create_connection((address, port), timeout=timeout)
        except OSError as exc:
            last_error = exc
    raise last_error or OSError(f"No address found for {host}")


def check_azure_endpoint(url: str) -> None:
    """Une chaîne de connexion Azure peut contenir n'importe quelle adresse."""
    if not AZURE_BLOB_URL.match(url):
        raise AddressNotAllowedError("Not an Azure Blob Storage address")
