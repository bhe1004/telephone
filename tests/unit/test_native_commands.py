from __future__ import annotations

from telephone.protocol.native_commands import (
    CommandDisposition,
    NativeCommandLedger,
    NativeCommandRequest,
)

PAIRING_ID = "pair-0123456789abcdef0123456789abcdef"
CLIENT_ID = "galaxy-client-0123456789abcdef"
SESSION_ID = "session-0123456789abcdef0123456789abcdef"


def _request(sequence: int, *, request_id: str | None = None) -> NativeCommandRequest:
    return NativeCommandRequest.from_payload(
        {
            "type": "native_control_command",
            "protocol_version": 1,
            "request_id": request_id or f"request-{sequence}",
            "client_id": CLIENT_ID,
            "command_seq": sequence,
            "session_id": SESSION_ID,
            "command": "CLEAR_EMERGENCY_STOP",
            "payload": {},
        },
        expected_client_id=CLIENT_ID,
    )


def test_command_ledger_distinguishes_duplicate_conflict_and_stale() -> None:
    ledger = NativeCommandLedger(max_entries_per_pairing=2)
    first = _request(4)
    ack = {"status": "EXECUTED", "command_seq": 4}

    assert ledger.inspect(PAIRING_ID, first).disposition is CommandDisposition.NEW
    ledger.record(PAIRING_ID, first, ack)
    duplicate = ledger.inspect(PAIRING_ID, first)
    assert duplicate.disposition is CommandDisposition.DUPLICATE
    assert duplicate.ack == ack

    conflict = _request(4, request_id="changed-request-id")
    assert ledger.inspect(PAIRING_ID, conflict).disposition is CommandDisposition.CONFLICT

    second = _request(5)
    third = _request(6)
    ledger.record(PAIRING_ID, second, {"status": "EXECUTED", "command_seq": 5})
    ledger.record(PAIRING_ID, third, {"status": "EXECUTED", "command_seq": 6})
    assert ledger.inspect(PAIRING_ID, first).disposition is CommandDisposition.STALE


def test_command_ledger_is_scoped_to_pairing_session() -> None:
    ledger = NativeCommandLedger()
    request = _request(9)
    ledger.record(PAIRING_ID, request, {"status": "EXECUTED"})

    assert ledger.inspect("pair-new-0123456789abcdef0123456789abcdef", request).disposition is (
        CommandDisposition.NEW
    )
