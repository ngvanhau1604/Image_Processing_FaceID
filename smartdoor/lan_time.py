"""Small LAN-only SNTP responder for aligning a demo ESP32 with its backend laptop.

Uses the laptop's wall clock directly; does not discipline or certify UTC.
"""

import argparse
import ipaddress
import socket
import struct
import time

PRIVATE_LANS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
NTP_EPOCH = 2_208_988_800


def timestamp(ns):
    seconds, remainder = divmod(ns, 1_000_000_000)
    return struct.pack("!II", (seconds + NTP_EPOCH) & 0xFFFFFFFF, (remainder << 32) // 1_000_000_000)


def reply_to(request, received_ns, transmitted_ns, reference_ns):
    if len(request) != 48 or request[0] & 7 != 3:
        return None
    version = (request[0] >> 3) & 7
    if version not in (3, 4):
        return None
    reply = bytearray(48)
    reply[0] = (version << 3) | 4
    reply[1] = 10  # Local-clock source; do not claim an external reference.
    reply[2] = request[2]
    reply[3] = 246  # Signed precision exponent -10 (roughly 1 ms).
    struct.pack_into("!I", reply, 8, 16 << 16)
    reply[12:16] = b"LOCL"
    reply[16:24] = timestamp(min(reference_ns, received_ns))
    reply[24:32] = request[40:48]
    reply[32:40] = timestamp(received_ns)
    reply[40:48] = timestamp(transmitted_ns)
    return bytes(reply)


def validate_lan(host, network):
    address = ipaddress.IPv4Address(host)
    subnet = ipaddress.IPv4Network(network, strict=False)
    if address not in subnet or not any(subnet.subnet_of(lan) for lan in PRIVATE_LANS):
        raise ValueError("Use a specific private IPv4 interface and its LAN subnet")
    if address in (subnet.network_address, subnet.broadcast_address):
        raise ValueError("Bind to a host address, not the network or broadcast address")
    return address, subnet


def serve_once(server, subnet, reference_ns):
    request, peer = server.recvfrom(65535)
    received = time.time_ns()
    if ipaddress.IPv4Address(peer[0]) not in subnet:
        return False
    reply = reply_to(request, received, time.time_ns(), reference_ns)
    if reply is None:
        return False
    server.sendto(reply, peer)
    print(f"NTP reply to {peer[0]}", flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="Laptop Wi-Fi IPv4 address")
    parser.add_argument("--network", required=True, help="Wi-Fi IPv4 subnet (CIDR)")
    args = parser.parse_args()
    try:
        address, network = validate_lan(args.host, args.network)
    except ValueError as exc:
        parser.error(str(exc))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            server.bind((str(address), 123))
        except OSError as exc:
            parser.exit(1, f"Cannot bind LAN UDP 123: {exc}\n")
        reference = time.time_ns()
        print(f"LAN time listening on {address}:123, clients {network}; source=laptop clock", flush=True)
        try:
            while True:
                serve_once(server, network, reference)
        except KeyboardInterrupt:
            print("\nLAN time stopped")


if __name__ == "__main__":
    main()
