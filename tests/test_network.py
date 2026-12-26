import socket
from unittest.mock import patch

import pytest

from app.connectors import network
from app.connectors.network import (
    AddressNotAllowedError,
    check_azure_endpoint,
    is_public,
)


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.5", "172.18.0.2", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
    "224.0.0.1", "::1", "fe80::1%eth0", "fd00::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1",
])
def test_internal_addresses_are_not_public(address):
    assert not is_public(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "2606:4700:4700::1111", "64:ff9b::808:808"])
def test_internet_addresses_are_public(address):
    assert is_public(address)


def _answers(*addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 22)) for address in addresses]


def test_connection_uses_the_address_that_was_checked():
    """Sinon un nom pourrait répondre une adresse publique, puis une interne."""
    with (
        patch.object(network.socket, "getaddrinfo", return_value=_answers("8.8.8.8")) as resolve,
        patch.object(network.socket, "create_connection") as connect,
    ):
        network.connect("sftp.example.com", 22, 1, allow_private=False)
    resolve.assert_called_once()
    connect.assert_called_once_with(("8.8.8.8", 22), timeout=1)


def test_one_internal_address_is_enough_to_refuse():
    with (
        patch.object(network.socket, "getaddrinfo", return_value=_answers("8.8.8.8", "10.0.0.1")),
        patch.object(network.socket, "create_connection") as connect,
        pytest.raises(AddressNotAllowedError),
    ):
        network.connect("sftp.example.com", 22, 1, allow_private=False)
    connect.assert_not_called()


def test_only_azure_addresses_are_accepted():
    check_azure_endpoint("https://moncompte.blob.core.windows.net/")
    for url in (
        "http://moncompte.blob.core.windows.net/",
        "http://azurite:10000/devstoreaccount1",
        "https://evil.example.com/.blob.core.windows.net",
        "https://evil.example.com?.blob.core.windows.net",
        "https://user@evil.example.com\\.blob.core.windows.net",
        "https://moncompte.blob.core.windows.net.evil.example.com/",
    ):
        with pytest.raises(AddressNotAllowedError):
            check_azure_endpoint(url)
