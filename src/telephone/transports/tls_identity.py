"""Ephemeral self-signed TLS identity pinned by the native pairing QR."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import ssl
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


@dataclass
class EphemeralTlsIdentity:
    ssl_context: ssl.SSLContext
    certificate_sha256: str
    certificate_der: bytes
    _temporary_directory: tempfile.TemporaryDirectory[str]

    @classmethod
    def create(cls, advertised_host: str) -> EphemeralTlsIdentity:
        private_key = ec.generate_private_key(ec.SECP256R1())
        subject = issuer = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, "Telephone Native Control")]
        )
        now = datetime.now(timezone.utc)
        try:
            subject_alt_name: x509.GeneralName = x509.IPAddress(
                ipaddress.ip_address(advertised_host)
            )
        except ValueError:
            subject_alt_name = x509.DNSName(advertised_host)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([subject_alt_name]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(private_key, hashes.SHA256())
        )
        certificate_pem = certificate.public_bytes(serialization.Encoding.PEM)
        certificate_der = certificate.public_bytes(serialization.Encoding.DER)
        private_key_pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )

        temporary_directory = tempfile.TemporaryDirectory(prefix="telephone-native-tls-")
        root = Path(temporary_directory.name)
        certificate_path = root / "certificate.pem"
        private_key_path = root / "private-key.pem"
        certificate_path.write_bytes(certificate_pem)
        private_key_path.write_bytes(private_key_pem)
        os.chmod(private_key_path, 0o600)

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certificate_path, private_key_path)
        return cls(
            ssl_context=context,
            certificate_sha256=hashlib.sha256(certificate_der).hexdigest(),
            certificate_der=certificate_der,
            _temporary_directory=temporary_directory,
        )

    def close(self) -> None:
        self._temporary_directory.cleanup()
