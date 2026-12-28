"""Non-destructive preflight for the selected Smart Door runtime."""
import argparse
import socket
import ssl
import sqlite3

from ipaddress import IPv4Address
from .lan_time import PRIVATE_LANS
from .storage import data_directory
from .vision import Vision


def check(folder, address=None):
    Vision(folder / "models").load()
    print("Smart Door IoT OK", folder)
    path = folder / "smartdoor.db"
    if not path.exists():
        if address:
            raise ValueError("Không có CSDL. Kiểm tra SMARTDOOR_HOME trước khi chạy LAN.")
        print("Chưa có CSDL tại đường dẫn này. Nếu đã có dữ liệu, kiểm tra SMARTDOOR_HOME.")
        return
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        accounts = db.execute("SELECT count(*) FROM accounts").fetchone()[0]
        templates = db.execute("SELECT count(*) FROM templates").fetchone()[0]
        print(f"Tài khoản: {accounts} | Mẫu: {templates}")
        print(f"SQLite: {path.stat().st_size / 1048576:.1f} MiB")
        if address and (not accounts or not db.execute(
            "SELECT 1 FROM devices WHERE id='door-kit' AND simulated=0"
        ).fetchone()):
            raise ValueError("Chưa có tài khoản hoặc door-kit")
    finally:
        db.close()
    if not address:
        return
    if not any(IPv4Address(address) in network for network in PRIVATE_LANS):
        raise ValueError("Cần IPv4 riêng của mạng LAN")
    tls = folder / "tls"
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(tls / "server.pem", tls / "server.key")
    client = ssl.create_default_context(cafile=str(tls / "ca.pem"))
    # A memory-only handshake checks the CA, key pair, expiry and IP SAN without a network request.
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    peer_in, peer_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    peer = server.wrap_bio(peer_in, peer_out, server_side=True)
    probe = client.wrap_bio(incoming, outgoing, server_hostname=address)
    for _ in range(8):
        try:
            probe.do_handshake()
            break
        except ssl.SSLWantReadError:
            peer_in.write(outgoing.read())
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                pass
            incoming.write(peer_out.read())
    else:
        raise ValueError("Không thể xác minh TLS")
    with socket.socket() as listener:
        listener.bind((address, 8443))
    print("TLS, IPv4, TCP 8443 OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address")
    check(data_directory(), parser.parse_args().address)
