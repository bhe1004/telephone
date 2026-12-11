from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from telephone.errors import ProtocolError
from telephone.protocol.native_control import NativePairingQr
from telephone.protocol.pairing import PairingOffer
from telephone.transports.network import format_endpoint_host, select_advertised_host
from telephone.transports.tls_identity import EphemeralTlsIdentity


def _pairing_qr() -> NativePairingQr:
    offer = PairingOffer(
        pairing_session_id="pair-0123456789abcdef0123456789abcdef",
        endpoint="wss://127.0.0.1:9443/v1/control",
        expires_at=1_900_000_000.0,
        secret="pairing-secret-0123456789abcdef0123456789abcdef",
    )
    return NativePairingQr.from_offer(
        offer,
        endpoint=offer.endpoint,
        certificate_sha256="ab" * 32,
    )


def test_native_pairing_uri_round_trip_is_strict() -> None:
    qr = _pairing_qr()

    decoded = NativePairingQr.from_uri(qr.to_uri())

    assert decoded == qr
    assert decoded.as_dict()["type"] == "native_pairing_qr"


@pytest.mark.parametrize(
    "uri",
    [
        "https://127.0.0.1/pair",
        _pairing_qr().to_uri() + "&unknown=value",
        _pairing_qr().to_uri().replace("wss%3A", "ws%3A"),
        _pairing_qr().to_uri().replace("certificate_sha256=", "certificate_sha256=AA"),
    ],
)
def test_native_pairing_uri_rejects_non_contract_values(uri: str) -> None:
    with pytest.raises(ProtocolError):
        NativePairingQr.from_uri(uri)


def test_ephemeral_tls_identity_matches_only_its_qr_pin() -> None:
    identity = EphemeralTlsIdentity.create("127.0.0.1")
    root = Path(identity._temporary_directory.name)
    try:
        qr = NativePairingQr(
            endpoint="wss://127.0.0.1:9443/v1/control",
            pairing_session_id="pair-0123456789abcdef0123456789abcdef",
            expires_at=1_900_000_000.0,
            secret="pairing-secret-0123456789abcdef0123456789abcdef",
            certificate_sha256=identity.certificate_sha256,
        )
        assert qr.matches_certificate(identity.certificate_der)
        assert not qr.matches_certificate(identity.certificate_der + b"tampered")
        assert identity.certificate_sha256 == hashlib.sha256(identity.certificate_der).hexdigest()
        assert (root / "private-key.pem").stat().st_mode & 0o777 == 0o600
    finally:
        identity.close()
    assert not root.exists()


def test_explicit_network_host_and_ipv6_formatting() -> None:
    assert select_advertised_host("127.0.0.1") == "127.0.0.1"
    assert format_endpoint_host("192.168.0.4") == "192.168.0.4"
    assert format_endpoint_host("2001:db8::5") == "[2001:db8::5]"
