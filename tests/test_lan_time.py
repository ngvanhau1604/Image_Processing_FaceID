"""Synthetic packets and a loopback exchange for the local demo clock."""

import ipaddress
import socket
import struct

import pytest

from smartdoor.lan_time import NTP_EPOCH, reply_to, serve_once, timestamp, validate_lan


def test_sntp_response_fields():
    packet = bytearray(48)
    packet[0] = 0x23
    packet[2] = 6
    packet[40:48] = b"12345678"
    reply = reply_to(packet, 1_250_000_000, 1_500_000_000, 1_000_000_000)
    assert len(reply) == len(packet) == 48
    assert reply[:4] == bytes([0x24, 10, 6, 246])
    assert reply[12:16] == b"LOCL"
    assert reply[24:32] == b"12345678"
    assert struct.unpack("!II", reply[32:40]) == (NTP_EPOCH + 1, 1 << 30)
    assert struct.unpack("!II", reply[40:48]) == (NTP_EPOCH + 1, 1 << 31)


def test_era_wrap_and_zero_transmit():
    assert timestamp((2**32-NTP_EPOCH)*1_000_000_000) == bytes(8)
    packet = bytearray(48)
    packet[0] = 0x1B
    reply = reply_to(packet, 1, 2, 0)
    assert reply[0] == 0x1C and reply[24:32] == bytes(8)


@pytest.mark.parametrize("packet", [bytes(47), bytes(49), bytes(48), bytes([0x24])+bytes(47), bytes([0x2b])+bytes(47)])
def test_reject_non_client_packets(packet):
    assert reply_to(packet, 1, 2, 0) is None


def test_lan_validation():
    _, subnet = validate_lan("192.168.1.8", "192.168.1.8/24")
    assert str(subnet) == "192.168.1.0/24"
    for host, network in [("0.0.0.0", "0.0.0.0/0"), ("8.8.8.8", "8.8.8.0/24"),
                          ("192.168.1.8", "192.168.2.0/24")]:
        with pytest.raises(ValueError):
            validate_lan(host, network)


def test_local_udp_exchange_and_wrong_subnet(capsys):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        server.bind(("127.0.0.1", 0))
        client.settimeout(1)
        packet = bytes([0x23]) + bytes(47)
        client.sendto(packet, server.getsockname())
        assert not serve_once(server, ipaddress.IPv4Network("192.168.1.0/24"), 0)
        client.sendto(packet, server.getsockname())
        assert serve_once(server, ipaddress.IPv4Network("127.0.0.0/8"), 0)
        reply, _ = client.recvfrom(48)
        assert reply[0] == 0x24
        assert "NTP reply to 127.0.0.1" in capsys.readouterr().out
