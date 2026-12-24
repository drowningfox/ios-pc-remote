"""HTTPS bootstrap for LAN installations. Never install trust on behalf of a user."""

from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
from pathlib import Path
import socket
import ssl

import psutil
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def lan_address(host: str) -> str:
    if host != "0.0.0.0":
        return str(ipaddress.IPv4Address(socket.gethostbyname(host)))
    preferred = []
    stats = psutil.net_if_stats()
    for name, entries in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        if any(word in name.lower() for word in (
            "loopback", "virtual", "vethernet", "wsl", "vmware", "bluetooth",
            "docker", "clash", "mihomo", "tailscale", "zerotier", "hyper-v",
        )):
            continue
        for entry in entries:
            if entry.family == socket.AF_INET:
                ip = ipaddress.ip_address(entry.address)
                if ip.is_private and not ip.is_link_local and not ip.is_loopback and not ip.is_unspecified:
                    wifi = any(x in name.lower() for x in ("wi-fi", "wlan", "无线"))
                    preferred.append((not wifi, entry.address))
    return min(preferred)[1] if preferred else "127.0.0.1"


def ensure_certificate(directory: Path, address: str) -> tuple[Path, Path]:
    cert = directory / "server.pem"
    key = directory / "server.key"
    ca = directory / "PC-Remote-LAN.cer"
    ip = ipaddress.ip_address(address)
    now = datetime.now(timezone.utc)
    if cert.is_file() and key.is_file() and ca.is_file():
        leaf = x509.load_pem_x509_certificate(cert.read_bytes())
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if (x509.IPAddress(ip) in names and leaf.not_valid_before_utc <= now
                and leaf.not_valid_after_utc > now + timedelta(days=1)):
            return cert, key

    # Sign exactly one certificate. Do not retain an authority capable of signing more.
    issuer = ec.generate_private_key(ec.SECP256R1())
    server = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PC Remote LAN Local CA")])
    ski = x509.SubjectKeyIdentifier.from_public_key(issuer.public_key())
    builder = (x509.CertificateBuilder().issuer_name(name)
               .not_valid_before(now - timedelta(minutes=5))
               .not_valid_after(now + timedelta(days=365)))
    root = (builder.subject_name(name).public_key(issuer.public_key())
            .serial_number(x509.random_serial_number())
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(ski, critical=False)
            .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False,
                key_encipherment=False, data_encipherment=False, key_agreement=False,
                key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
            .sign(issuer, hashes.SHA256()))
    addresses = [x509.IPAddress(ip)]
    if not ip.is_loopback:
        addresses.append(x509.IPAddress(ipaddress.ip_address("127.0.0.1")))
    leaf = (builder.subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PC Remote LAN")]))
            .public_key(server.public_key()).serial_number(x509.random_serial_number())
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName(addresses), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(server.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(issuer, hashes.SHA256()))
    key.write_bytes(server.private_bytes(serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    ca.write_bytes(root.public_bytes(serialization.Encoding.DER))
    cert.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    return cert, key


def pairing_origin(directory: Path, host: str, port: int) -> str:
    address = lan_address(host)
    ca = directory / "PC-Remote-LAN.cer"
    try:
        public = ca.read_bytes()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=public)
        with socket.create_connection((address, port), timeout=4) as raw:
            with context.wrap_socket(raw, server_hostname=address):
                pass
    except OSError as exc:
        raise SystemExit("无法验证本机 HTTPS 服务。请检查端口和网络，停止旧服务后重新启动。") from exc
    if address == "127.0.0.1":
        raise SystemExit("没有找到可用的局域网地址。请先连接 Wi-Fi 或有线网络，再重启服务。")
    print("首次使用请通过可信方式将以下公用证书传到手机，核对指纹后安装并信任。")
    print(ca)
    print("SHA-256", hashlib.sha256(public).hexdigest().upper())
    print("请勿分享 .key 文件。若证书有警告，请停止连接。")
    return f"https://{address}:{port}"
