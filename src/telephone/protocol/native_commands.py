"""Validation and reconnect-stable deduplication for native reliable commands."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Any

from telephone.errors import ProtocolError
from telephone.protocol.constants import PROTOCOL_VERSION
from telephone.protocol.native_control import validate_client_id, validate_request_id

MAX_WIRE_INTEGER = (1 << 63) - 1
NATIVE_COMMANDS = frozenset(
    {
        "CONFIGURE_CAMERAS",
        "CLEAR_EMERGENCY_STOP",
        "START_EPISODE",
        "FINISH_EPISODE",
        "SAVE_EPISODE",
        "RETRY_EPISODE",
        "DISCARD_EPISODE",
        "STOP_SESSION",
    }
)
COMMAND_FIELDS = frozenset(
    {
        "type",
        "protocol_version",
        "request_id",
        "client_id",
        "command_seq",
        "session_id",
        "command",
        "payload",
    }
)


@dataclass(frozen=True)
class NativeCommandRequest:
    request_id: str
    client_id: str
    command_seq: int
    session_id: str
    command: str
    payload: dict[str, Any]
    fingerprint: str

    @classmethod
    def from_payload(
        cls,
        raw: dict[str, Any],
        *,
        expected_client_id: str,
    ) -> NativeCommandRequest:
        if set(raw) != COMMAND_FIELDS:
            raise ProtocolError("Native command fields are missing or unknown.")
        if raw.get("type") != "native_control_command" or raw.get("protocol_version") != PROTOCOL_VERSION:
            raise ProtocolError("Native command type or protocol version is unsupported.")
        request_id = validate_request_id(raw.get("request_id"))
        client_id = validate_client_id(raw.get("client_id"))
        if not hmac.compare_digest(client_id, expected_client_id):
            raise ProtocolError("Native command client_id does not own this connection.")
        command_seq = raw.get("command_seq")
        if (
            isinstance(command_seq, bool)
            or not isinstance(command_seq, int)
            or not 0 <= command_seq <= MAX_WIRE_INTEGER
        ):
            raise ProtocolError("command_seq must be a signed 64-bit non-negative integer.")
        session_id = raw.get("session_id")
        if not isinstance(session_id, str) or not 16 <= len(session_id) <= 128:
            raise ProtocolError("session_id must contain 16-128 characters.")
        command = raw.get("command")
        if not isinstance(command, str) or command not in NATIVE_COMMANDS:
            raise ProtocolError("Native command is unsupported.")
        payload = raw.get("payload")
        if not isinstance(payload, dict):
            raise ProtocolError("Native command payload must be an object.")
        if command == "CONFIGURE_CAMERAS":
            cls._validate_camera_payload(payload)
        elif payload:
            raise ProtocolError(f"{command} requires an empty payload.")
        canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        return cls(
            request_id=request_id,
            client_id=client_id,
            command_seq=command_seq,
            session_id=session_id,
            command=command,
            payload=dict(payload),
            fingerprint=hashlib.sha256(canonical).hexdigest(),
        )

    @staticmethod
    def _validate_camera_payload(payload: dict[str, Any]) -> None:
        if set(payload) != {"camera_ids", "adjust_on_pc"}:
            raise ProtocolError("CONFIGURE_CAMERAS payload fields are missing or unknown.")
        camera_ids = payload["camera_ids"]
        if (
            not isinstance(camera_ids, list)
            or len(camera_ids) > 3
            or any(
                not isinstance(item, str) or item not in {"front", "side", "top"}
                for item in camera_ids
            )
            or len(set(camera_ids)) != len(camera_ids)
        ):
            raise ProtocolError("CONFIGURE_CAMERAS camera_ids are invalid.")
        if not isinstance(payload["adjust_on_pc"], bool):
            raise ProtocolError("CONFIGURE_CAMERAS adjust_on_pc must be boolean.")


class CommandDisposition(str, Enum):
    NEW = "NEW"
    DUPLICATE = "DUPLICATE"
    CONFLICT = "CONFLICT"
    STALE = "STALE"


@dataclass(frozen=True)
class CommandLedgerResult:
    disposition: CommandDisposition
    ack: dict[str, Any] | None = None


@dataclass
class _ClientLedger:
    highest_sequence: int = -1
    entries: OrderedDict[int, tuple[str, dict[str, Any]]] | None = None

    def __post_init__(self) -> None:
        if self.entries is None:
            self.entries = OrderedDict()


class NativeCommandLedger:
    def __init__(self, *, max_entries_per_pairing: int = 256) -> None:
        if max_entries_per_pairing <= 0:
            raise ValueError("max_entries_per_pairing must be positive.")
        self._max_entries = max_entries_per_pairing
        self._clients: dict[tuple[str, str], _ClientLedger] = {}

    def inspect(self, pairing_session_id: str, request: NativeCommandRequest) -> CommandLedgerResult:
        ledger = self._clients.setdefault(
            (pairing_session_id, request.client_id),
            _ClientLedger(),
        )
        assert ledger.entries is not None
        existing = ledger.entries.get(request.command_seq)
        if existing is not None:
            fingerprint, ack = existing
            if hmac.compare_digest(fingerprint, request.fingerprint):
                return CommandLedgerResult(CommandDisposition.DUPLICATE, dict(ack))
            return CommandLedgerResult(CommandDisposition.CONFLICT)
        if request.command_seq <= ledger.highest_sequence:
            return CommandLedgerResult(CommandDisposition.STALE)
        return CommandLedgerResult(CommandDisposition.NEW)

    def record(
        self,
        pairing_session_id: str,
        request: NativeCommandRequest,
        ack: dict[str, Any],
    ) -> None:
        ledger = self._clients.setdefault(
            (pairing_session_id, request.client_id),
            _ClientLedger(),
        )
        assert ledger.entries is not None
        ledger.highest_sequence = max(ledger.highest_sequence, request.command_seq)
        ledger.entries[request.command_seq] = (request.fingerprint, dict(ack))
        while len(ledger.entries) > self._max_entries:
            ledger.entries.popitem(last=False)
