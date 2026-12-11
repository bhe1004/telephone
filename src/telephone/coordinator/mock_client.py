"""Deterministic in-process app client for Phase 3 contract testing."""

from __future__ import annotations

from typing import Any

from telephone.coordinator.server import Coordinator
from telephone.errors import AuthenticationError, RequestValidationError
from telephone.protocol.constants import PROTOCOL_VERSION, SESSION_CONFIG_VERSION
from telephone.protocol.messages import ControlEvent


class MockAppClient:
    def __init__(self, coordinator: Coordinator, *, client_id: str = "mock-phone") -> None:
        self.coordinator = coordinator
        self.client_id = client_id
        self.credential: str | None = None
        self.session_id: str | None = None

    def pair(self) -> dict[str, str | int | float]:
        offer = self.coordinator.pairing_offer()
        credential = self.coordinator.pair_app(
            pairing_session_id=offer.pairing_session_id,
            secret=offer.secret,
            client_id=self.client_id,
        )
        self.credential = credential.token
        return credential.app_payload()

    def get_catalog(self) -> dict[str, Any]:
        return self.coordinator.runtime_catalog(self._credential())

    def start_session(self, request: object) -> dict[str, Any]:
        try:
            started = self.coordinator.start_app_session(self._credential(), request)
        except RequestValidationError as error:
            request_id = request.get("request_id") if isinstance(request, dict) else None
            return {
                "type": "session_rejected",
                "protocol_version": PROTOCOL_VERSION,
                "session_config_version": SESSION_CONFIG_VERSION,
                "request_id": request_id if isinstance(request_id, str) else None,
                "errors": list(error.field_errors),
            }
        self.session_id = started.session_id
        return started.as_dict()

    def stop_session(self) -> None:
        if self.session_id is None:
            raise AuthenticationError("Mock app has no active session.")
        self.coordinator.stop_app_session(self._credential(), session_id=self.session_id)
        self.session_id = None

    def clear_emergency_stop(self) -> None:
        if self.session_id is None:
            raise AuthenticationError("Mock app has no active session.")
        self.coordinator.clear_app_emergency_stop(self._credential(), session_id=self.session_id)

    def recording_command(self, command: str) -> None:
        if self.session_id is None:
            raise AuthenticationError("Mock app has no active session.")
        self.coordinator.app_recording_command(
            self._credential(),
            session_id=self.session_id,
            command=command,
        )

    def configure_cameras(
        self,
        camera_ids: tuple[str, ...],
        *,
        adjust_on_pc: bool = False,
    ) -> dict[str, Any]:
        if self.session_id is None:
            raise AuthenticationError("Mock app has no active session.")
        return self.coordinator.configure_app_cameras(
            self._credential(),
            session_id=self.session_id,
            camera_ids=camera_ids,
            adjust_on_pc=adjust_on_pc,
        )

    def events(self, *, after_sequence: int = -1) -> tuple[ControlEvent, ...]:
        return self.coordinator.control_events(self._credential(), after_sequence=after_sequence)

    def _credential(self) -> str:
        if self.credential is None:
            raise AuthenticationError("Mock app is not paired.")
        return self.credential
