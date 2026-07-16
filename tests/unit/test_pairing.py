from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from telephone.errors import AuthenticationError, PairingError
from telephone.protocol.pairing import PairingManager, PairingState

SCHEMA_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1" / "schemas"


def _validate(schema_name: str, payload: dict) -> None:
    schema = json.loads((SCHEMA_ROOT / schema_name).read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(payload)


def test_pairing_secret_is_one_time_and_status_is_redacted() -> None:
    pairing = PairingManager()
    offer = pairing.start(endpoint="inprocess://test")

    assert offer.secret not in repr(offer)
    with pytest.raises(PairingError, match="Invalid pairing credentials"):
        pairing.pair(
            pairing_session_id=offer.pairing_session_id,
            secret="wrong-secret",
            client_id="phone",
        )

    credential = pairing.pair(
        pairing_session_id=offer.pairing_session_id,
        secret=offer.secret,
        client_id="phone",
    )
    assert credential.token not in repr(credential)
    _validate("pairing_offer.schema.json", offer.qr_payload())
    _validate("pairing_accepted.schema.json", credential.app_payload())
    assert pairing.authenticate(credential.token) == credential
    assert pairing.state is PairingState.PAIRED
    with pytest.raises(PairingError, match="No active pairing offer"):
        pairing.current_offer()

    serialized_status = json.dumps(pairing.redacted_status())
    assert offer.secret not in serialized_status
    assert credential.token not in serialized_status


def test_pairing_offer_and_credential_expire_with_explicit_errors() -> None:
    now = [100.0]
    pairing = PairingManager(
        clock=lambda: now[0],
        offer_ttl_seconds=10,
        credential_ttl_seconds=20,
    )
    offer = pairing.start(endpoint="inprocess://test")
    now[0] = 111.0
    with pytest.raises(PairingError, match="expired"):
        pairing.current_offer()

    offer = pairing.start(endpoint="inprocess://test")
    credential = pairing.pair(
        pairing_session_id=offer.pairing_session_id,
        secret=offer.secret,
        client_id="phone",
    )
    now[0] = 132.0
    with pytest.raises(AuthenticationError, match="expired"):
        pairing.authenticate(credential.token)


def test_pairing_stop_invalidates_credential() -> None:
    pairing = PairingManager()
    offer = pairing.start(endpoint="inprocess://test")
    credential = pairing.pair(
        pairing_session_id=offer.pairing_session_id,
        secret=offer.secret,
        client_id="phone",
    )

    pairing.stop()

    assert pairing.state is PairingState.STOPPED
    with pytest.raises(AuthenticationError, match="No app"):
        pairing.authenticate(credential.token)
