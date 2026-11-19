"""HTTPS on localhost (SEC-19, part of ARCHITECTURE X-01 / X-12): a self-signed certificate for the prototype.

    cd backend
    .venv\\Scripts\\python -m app.tls keygen [--dir ..\\data\\keys\\tls] [--days 397] [--force]
    .venv\\Scripts\\python -m app.tls show

The certificate covers ``localhost``, ``127.0.0.1`` and ``::1``. It is its own trust anchor (basic constraints
CA, path length 0), so it can be imported into the Windows "Trusted Root Certification Authorities" store for the
current user, or passed to clients as their CA file. Set ``TLS_CERT`` and ``TLS_KEY`` in ``.env`` to serve HTTPS.
This is prototype TLS: a production deployment uses a certificate from the purchaser's PKI (ARCHITECTURE §7.1).
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app.ipdr.config import PROJECT_ROOT

DEFAULT_DIR = PROJECT_ROOT / "data" / "keys" / "tls"
CERT_NAME, KEY_NAME = "localhost.crt", "localhost.key"


def keygen(directory: Path, days: int = 397, force: bool = False) -> tuple[Path, Path]:
    """Create an ECDSA P-256 key and a self-signed certificate for localhost; returns (cert, key)."""
    d = Path(directory)
    cert_path, key_path = d / CERT_NAME, d / KEY_NAME
    if (cert_path.exists() or key_path.exists()) and not force:
        raise FileExistsError(f"{cert_path} or {key_path} exists; use --force to replace them")
    d.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "IPDR Analysis local prototype")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([
            x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            x509.IPAddress(ipaddress.ip_address("::1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=False, content_commitment=False,
                                     key_encipherment=False, data_encipherment=False, key_agreement=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    if key_path.exists():
        os.chmod(key_path, stat.S_IWRITE | stat.S_IREAD)
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    os.chmod(key_path, stat.S_IREAD | stat.S_IWRITE)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def describe(cert_path: Path) -> dict:
    cert = x509.load_pem_x509_certificate(Path(cert_path).read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return {"subject": cert.subject.rfc4514_string(), "not_after": cert.not_valid_after_utc.isoformat(),
            "sha256": cert.fingerprint(hashes.SHA256()).hex(),
            "names": [str(n.value) for n in san]}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.tls", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen", help="create a self-signed localhost certificate and key")
    k.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    k.add_argument("--days", type=int, default=397)
    k.add_argument("--force", action="store_true")
    s = sub.add_parser("show", help="describe the certificate")
    s.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    args = p.parse_args(argv)
    if args.cmd == "keygen":
        try:
            cert, key = keygen(args.dir, args.days, args.force)
        except FileExistsError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        info = describe(cert)
        print(f"certificate {cert}\nkey         {key}\nnames {', '.join(info['names'])}; valid until {info['not_after']}")
        print(f"SHA-256 {info['sha256']}\nSet in .env:  TLS_CERT={cert}\n              TLS_KEY={key}")
        return 0
    info = describe(Path(args.dir) / CERT_NAME)
    print("\n".join(f"{k}: {v}" for k, v in info.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
