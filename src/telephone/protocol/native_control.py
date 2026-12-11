"""Native-app pairing QR and reliable control-plane wire primitives."""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from telephone.errors import ProtocolError
from telephone.protocol.constants import PROTOCOL_VERSION
from telephone.protocol.pairing import PairingOffer

CERTIFICATE_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CLIENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
NATIVE_PAIRING_QUERY_FIELDS = frozenset(
    {
        "type",
        "protocol_version",
        "endpoint",
        "pairing_session_id",
        "expires_at",
        "secret",
        "certificate_sha256",
    }
)


def validate_native_endpoint(endpoint: object) -> str:
    if not isinstance(endpoint, str) or not endpoint:
        raise ProtocolError("Native control endpoint must be a non-empty WSS URL.")
    parsed = urlsplit(endpoint)
    try:
        port = parsed.port
    except ValueError as error:
        raise ProtocolError("Native control endpoint contains an invalid port.") from error
    if (
        parsed.scheme != "wss"
        or parsed.path != "/v1/control"
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
        or parsed.hostname is None
        or port is None
        or not 1 <= port <= 65535
    ):
        raise ProtocolError("Native control endpoint must be wss://HOST:PORT/v1/control.")
    if parsed.hostname in {"0.0.0.0", "::", "localhost"}:
        raise ProtocolError("Native control endpoint must advertise a routable host.")
    return endpoint


def validate_client_id(client_id: object) -> str:
    if not isinstance(client_id, str) or CLIENT_ID_PATTERN.fullmatch(client_id) is None:
        raise ProtocolError("client_id must be an 8-128 character app identifier.")
    return client_id


def validate_request_id(request_id: object) -> str:
    if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
        raise ProtocolError("request_id must be a non-empty string up to 128 characters.")
    return request_id


@dataclass(frozen=True)
class NativePairingQr:
    endpoint: str
    pairing_session_id: str
    expires_at: float
    secret: str
    certificate_sha256: str
    protocol_version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if self.protocol_version != PROTOCOL_VERSION:
            raise ProtocolError(f"Runtime requires protocol version {PROTOCOL_VERSION}.")
        validate_native_endpoint(self.endpoint)
        if not isinstance(self.pairing_session_id, str) or not 16 <= len(self.pairing_session_id) <= 128:
            raise ProtocolError("pairing_session_id must contain 16-128 characters.")
        if not isinstance(self.expires_at, (int, float)) or self.expires_at <= 0:
            raise ProtocolError("Pairing QR expiry must be a positive Unix timestamp.")
        if not isinstance(self.secret, str) or not 32 <= len(self.secret) <= 256:
            raise ProtocolError("Pairing QR secret must contain 32-256 characters.")
        if (
            not isinstance(self.certificate_sha256, str)
            or CERTIFICATE_SHA256_PATTERN.fullmatch(self.certificate_sha256) is None
        ):
            raise ProtocolError("TLS certificate fingerprint must be 64 lowercase hex characters.")

    @classmethod
    def from_offer(
        cls,
        offer: PairingOffer,
        *,
        endpoint: str,
        certificate_sha256: str,
    ) -> NativePairingQr:
        return cls(
            endpoint=endpoint,
            pairing_session_id=offer.pairing_session_id,
            expires_at=offer.expires_at,
            secret=offer.secret,
            certificate_sha256=certificate_sha256,
            protocol_version=offer.protocol_version,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "type": "native_pairing_qr",
            "protocol_version": self.protocol_version,
            "endpoint": self.endpoint,
            "pairing_session_id": self.pairing_session_id,
            "expires_at": self.expires_at,
            "secret": self.secret,
            "certificate_sha256": self.certificate_sha256,
        }

    def to_uri(self) -> str:
        return "telephone://pair?" + urlencode(self.as_dict())

    @classmethod
    def from_uri(cls, uri: str) -> NativePairingQr:
        if not isinstance(uri, str):
            raise ProtocolError("Native pairing QR must be a URI string.")
        parsed = urlsplit(uri)
        if parsed.scheme != "telephone" or parsed.netloc != "pair" or parsed.path not in {"", "/"}:
            raise ProtocolError("Native pairing URI must use telephone://pair.")
        if parsed.fragment:
            raise ProtocolError("Native pairing URI must not contain a fragment.")
        query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
        if set(query) != NATIVE_PAIRING_QUERY_FIELDS or any(len(values) != 1 for values in query.values()):
            raise ProtocolError("Native pairing URI fields are missing, duplicated, or unknown.")
        values = {key: items[0] for key, items in query.items()}
        if values["type"] != "native_pairing_qr":
            raise ProtocolError("Native pairing URI contains an unsupported payload type.")
        try:
            protocol_version = int(values["protocol_version"])
            expires_at = float(values["expires_at"])
        except ValueError as error:
            raise ProtocolError("Native pairing URI version or expiry is malformed.") from error
        return cls(
            endpoint=values["endpoint"],
            pairing_session_id=values["pairing_session_id"],
            expires_at=expires_at,
            secret=values["secret"],
            certificate_sha256=values["certificate_sha256"],
            protocol_version=protocol_version,
        )

    def matches_certificate(self, certificate_der: bytes) -> bool:
        import hashlib

        actual = hashlib.sha256(certificate_der).hexdigest()
        return hmac.compare_digest(actual, self.certificate_sha256)
