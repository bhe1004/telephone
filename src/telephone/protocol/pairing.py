"""Transport-independent one-time pairing and credential lifecycle."""

from __future__ import annotations

import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from threading import RLock
from urllib.parse import urlencode

from telephone.errors import AuthenticationError, LifecycleError, PairingError
from telephone.protocol.constants import (
    PAIRING_CREDENTIAL_TTL_SECONDS,
    PAIRING_OFFER_TTL_SECONDS,
    PROTOCOL_VERSION,
)


class PairingState(str, Enum):
    STOPPED = "STOPPED"
    OFFERED = "OFFERED"
    PAIRED = "PAIRED"


class PairingExpiryKind(str, Enum):
    NONE = "NONE"
    OFFER = "OFFER"
    CREDENTIAL = "CREDENTIAL"


@dataclass(frozen=True)
class PairingExpiration:
    kind: PairingExpiryKind
    pairing_session_id: str | None = None
    client_id: str | None = None


@dataclass(frozen=True)
class PairingOffer:
    pairing_session_id: str
    endpoint: str
    expires_at: float
    secret: str = field(repr=False)
    protocol_version: int = PROTOCOL_VERSION

    def qr_payload(self) -> dict[str, str | int | float]:
        return {
            "type": "pairing_offer",
            "protocol_version": self.protocol_version,
            "endpoint": self.endpoint,
            "pairing_session_id": self.pairing_session_id,
            "expires_at": self.expires_at,
            "secret": self.secret,
        }

    def to_uri(self) -> str:
        return "telephone://pair?" + urlencode(self.qr_payload())


@dataclass(frozen=True)
class PairingCredential:
    pairing_session_id: str
    client_id: str
    expires_at: float
    token: str = field(repr=False)
    protocol_version: int = PROTOCOL_VERSION

    def app_payload(self) -> dict[str, str | int | float]:
        return {
            "type": "pairing_accepted",
            "protocol_version": self.protocol_version,
            "pairing_session_id": self.pairing_session_id,
            "client_id": self.client_id,
            "credential": self.token,
            "expires_at": self.expires_at,
        }


class PairingManager:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        offer_ttl_seconds: int = PAIRING_OFFER_TTL_SECONDS,
        credential_ttl_seconds: int = PAIRING_CREDENTIAL_TTL_SECONDS,
    ) -> None:
        self._clock = clock
        self._offer_ttl_seconds = int(offer_ttl_seconds)
        self._credential_ttl_seconds = int(credential_ttl_seconds)
        if self._offer_ttl_seconds <= 0 or self._credential_ttl_seconds <= 0:
            raise ValueError("Pairing TTL values must be positive.")
        self._lock = RLock()
        self._state = PairingState.STOPPED
        self._offer: PairingOffer | None = None
        self._credential: PairingCredential | None = None

    @property
    def state(self) -> PairingState:
        with self._lock:
            return self._state

    def start(self, *, endpoint: str) -> PairingOffer:
        if not isinstance(endpoint, str) or not endpoint.strip():
            raise LifecycleError("Pairing endpoint must be a non-empty string.")
        now = self._clock()
        offer = PairingOffer(
            pairing_session_id=f"pair-{secrets.token_hex(16)}",
            endpoint=endpoint,
            expires_at=now + self._offer_ttl_seconds,
            secret=secrets.token_urlsafe(32),
        )
        with self._lock:
            self._offer = offer
            self._credential = None
            self._state = PairingState.OFFERED
        return offer

    def current_offer(self) -> PairingOffer:
        with self._lock:
            expiration = self._expire_locked()
            if expiration.kind is PairingExpiryKind.OFFER:
                raise PairingError(
                    "The pairing offer has expired.",
                    hint="Request a new pairing code from the Telephone runtime.",
                )
            offer = self._offer
            if self._state is not PairingState.OFFERED or offer is None:
                raise PairingError("No active pairing offer is available.")
            return offer

    def pair(
        self,
        *,
        pairing_session_id: str,
        secret: str,
        client_id: str,
    ) -> PairingCredential:
        if not isinstance(client_id, str) or not client_id.strip() or len(client_id) > 128:
            raise PairingError("client_id must be a non-empty string up to 128 characters.")
        if not isinstance(pairing_session_id, str) or not isinstance(secret, str):
            raise PairingError("Invalid pairing credentials.")
        with self._lock:
            offer = self.current_offer()
            valid = hmac.compare_digest(pairing_session_id, offer.pairing_session_id)
            valid = valid and hmac.compare_digest(secret, offer.secret)
            if not valid:
                raise PairingError("Invalid pairing credentials.")
            credential = PairingCredential(
                pairing_session_id=offer.pairing_session_id,
                client_id=client_id.strip(),
                expires_at=self._clock() + self._credential_ttl_seconds,
                token=secrets.token_urlsafe(48),
            )
            self._offer = None
            self._credential = credential
            self._state = PairingState.PAIRED
            return credential

    def authenticate(self, token: str) -> PairingCredential:
        if not isinstance(token, str):
            raise AuthenticationError("Missing or invalid app credential.")
        with self._lock:
            expiration = self._expire_locked()
            if expiration.kind is PairingExpiryKind.CREDENTIAL:
                raise AuthenticationError(
                    "The app credential has expired.",
                    hint="Pair the app with Telephone again.",
                )
            credential = self._credential
            if self._state is not PairingState.PAIRED or credential is None:
                raise AuthenticationError("No app is currently paired.")
            if not hmac.compare_digest(token, credential.token):
                raise AuthenticationError("Missing or invalid app credential.")
            return credential

    def expire_if_needed(self) -> PairingExpiration:
        """Expire stale state and describe what the runtime must reconcile."""
        with self._lock:
            return self._expire_locked()

    def stop(self) -> None:
        with self._lock:
            self._offer = None
            self._credential = None
            self._state = PairingState.STOPPED

    def redacted_status(self) -> dict[str, str | float | None]:
        with self._lock:
            self._expire_locked()
            offer = self._offer
            credential = self._credential
            return {
                "state": self._state.value,
                "pairing_session_id": (
                    credential.pairing_session_id
                    if credential is not None
                    else offer.pairing_session_id
                    if offer is not None
                    else None
                ),
                "client_id": credential.client_id if credential is not None else None,
                "expires_at": (
                    credential.expires_at
                    if credential is not None
                    else offer.expires_at
                    if offer is not None
                    else None
                ),
            }

    def _expire_locked(self) -> PairingExpiration:
        now = self._clock()
        if self._offer is not None and now >= self._offer.expires_at:
            pairing_session_id = self._offer.pairing_session_id
            self._offer = None
            self._state = PairingState.STOPPED
            return PairingExpiration(PairingExpiryKind.OFFER, pairing_session_id)
        if self._credential is not None and now >= self._credential.expires_at:
            pairing_session_id = self._credential.pairing_session_id
            client_id = self._credential.client_id
            self._credential = None
            self._state = PairingState.STOPPED
            return PairingExpiration(
                PairingExpiryKind.CREDENTIAL,
                pairing_session_id,
                client_id,
            )
        return PairingExpiration(PairingExpiryKind.NONE)
