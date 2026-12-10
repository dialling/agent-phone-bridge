from __future__ import annotations

import datetime
import os
import ssl
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


@dataclass(frozen=True)
class LanDropIdentity:
    """Persistent RSA-2048 self-signed X.509 identity compatible with LocalSend v2.2 mTLS."""

    cert_path: Path
    key_path: Path
    fingerprint: str  # 64-char UPPERCASE hex SHA-256 of DER certificate


def compute_cert_fingerprint(cert_pem_bytes: bytes) -> str:
    cert = x509.load_pem_x509_certificate(cert_pem_bytes)
    return cert.fingerprint(hashes.SHA256()).hex().upper()


def load_or_create_identity(state_dir: Path) -> LanDropIdentity:
    """Load existing RSA-2048 cert/key from `state_dir`, or generate a fresh LocalSend-compatible pair."""
    state_dir = state_dir.expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    cert_path = state_dir / "lan_drop_cert.pem"
    key_path = state_dir / "lan_drop_key.pem"

    if cert_path.exists() and key_path.exists():
        try:
            fp = compute_cert_fingerprint(cert_path.read_bytes())
            if len(fp) == 64:
                return LanDropIdentity(cert_path=cert_path, key_path=key_path, fingerprint=fp)
        except Exception:
            pass

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "LocalSend User")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .sign(private_key, hashes.SHA256())
    )

    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_path.write_bytes(cert_pem)
    key_path.write_bytes(key_pem)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass

    fp = cert.fingerprint(hashes.SHA256()).hex().upper()
    return LanDropIdentity(cert_path=cert_path, key_path=key_path, fingerprint=fp)


def build_server_ssl_context(identity: LanDropIdentity) -> ssl.SSLContext:
    """Create a TLS server context presenting our self-signed certificate."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(identity.cert_path), keyfile=str(identity.key_path))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # LocalSend clients authenticate peers via cert fingerprint rather than public CA chains.
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def build_client_ssl_context(identity: LanDropIdentity) -> ssl.SSLContext:
    """Create a TLS client context presenting our mTLS cert to peers (required by LocalSend v2.2)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(identity.cert_path), keyfile=str(identity.key_path))
    return ctx
