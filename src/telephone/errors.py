"""User-facing Telephone error hierarchy."""

from __future__ import annotations


class TelephoneError(Exception):
    """Base class for expected errors that should not show a traceback by default."""

    def __init__(self, message: str, *, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint


class ConfigurationError(TelephoneError):
    """Configuration is missing, malformed, or unsafe."""


class LifecycleError(TelephoneError):
    """A component received an invalid lifecycle transition."""


class NetworkError(TelephoneError):
    """A local or remote network endpoint could not be used."""


class ProtocolError(TelephoneError):
    """A wire packet is malformed, unauthenticated, stale, or incompatible."""


class TransportError(TelephoneError):
    """A teleoperation transport worker or endpoint failed."""


class SessionBusyError(TelephoneError):
    """A second session was requested while another session owns the runtime."""


class RegistryError(TelephoneError):
    """An environment or robot ID is unknown, duplicated, or incompatible."""


class EnvironmentLifecycleError(TelephoneError):
    """An environment operation was requested in an invalid lifecycle state."""


class ActionValidationError(TelephoneError):
    """An action does not satisfy the public Telephone action contract."""


class ObservationError(TelephoneError):
    """An observation selection or produced value violates its declared contract."""


class PairingError(TelephoneError):
    """A pairing offer is invalid, expired, consumed, or unavailable."""


class AuthenticationError(TelephoneError):
    """An app credential is missing, expired, or invalid."""


class RequestValidationError(TelephoneError):
    """An app request contains one or more field-level validation errors."""

    def __init__(self, message: str, *, field_errors: tuple[dict[str, object], ...]):
        super().__init__(message, hint="Correct the reported fields and retry the request.")
        self.field_errors = field_errors


class SessionStartError(TelephoneError):
    """A validated session could not construct its runtime resources."""


class RecordingError(TelephoneError):
    """A dataset writer or recording lifecycle operation failed."""


class RecordingIntegrityError(RecordingError):
    """Unrecorded state mutation made the current episode unsafe to keep."""
