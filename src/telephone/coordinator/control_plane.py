"""Authenticated app control plane and lazy environment session ownership."""

from __future__ import annotations

import hmac
import secrets
import time
from collections import deque
from dataclasses import dataclass
from threading import Event, RLock, Thread, current_thread
from typing import Any, Protocol

from telephone.control.selection import DEFAULT_CONTROLLER
from telephone.coordinator.catalog import RuntimeCatalog
from telephone.coordinator.session_config import SessionConfig, validate_start_session
from telephone.coordinator.session_manager import SessionManager, SessionState
from telephone.environment import make
from telephone.envs.base.environment import TelephoneEnvironment
from telephone.errors import (
    AuthenticationError,
    LifecycleError,
    RequestValidationError,
    SessionStartError,
)
from telephone.logging_config import get_logger
from telephone.protocol.messages import ControlEvent, ControlEventType, SessionStarted
from telephone.protocol.pairing import (
    PairingCredential,
    PairingExpiryKind,
    PairingManager,
    PairingOffer,
)

LOGGER = get_logger(__name__)


@dataclass(frozen=True)
class ActiveSessionSnapshot:
    session_id: str
    config: SessionConfig


@dataclass
class _ActiveSession:
    session_id: str
    config: SessionConfig
    environment: TelephoneEnvironment
    runtime: SessionRuntime | None


class SessionRuntime(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...

    def clear_emergency_stop(self) -> None: ...

    def submit_recording_command(self, command: str) -> None: ...

    def execute_recording_command(
        self,
        command: str,
        *,
        client_id: str,
        command_seq: int,
    ) -> dict[str, Any]: ...

    def configure_cameras(
        self,
        camera_ids: tuple[str, ...],
        *,
        adjust_on_pc: bool,
    ) -> dict[str, Any]: ...

    def process_gui_events(self) -> None: ...

    def raise_worker_error(self) -> None: ...

    def is_running(self) -> bool: ...

    def transport_descriptor(self) -> dict[str, Any]: ...

    def status(self) -> dict[str, Any]: ...


class CoordinatorControlPlane:
    def __init__(
        self,
        *,
        sessions: SessionManager,
        catalog: RuntimeCatalog,
        pairing: PairingManager | None = None,
        event_limit: int = 256,
        pairing_watchdog_interval_seconds: float = 0.25,
        session_runtime_factory: Any | None = None,
        environment_render_mode: str | None = None,
        environment_controller: str = DEFAULT_CONTROLLER,
    ) -> None:
        if event_limit <= 0:
            raise ValueError("event_limit must be positive.")
        if pairing_watchdog_interval_seconds <= 0:
            raise ValueError("pairing_watchdog_interval_seconds must be positive.")
        self.sessions = sessions
        self.catalog = catalog
        self.pairing = PairingManager() if pairing is None else pairing
        self._lock = RLock()
        self._started = False
        self._endpoint: str | None = None
        self._catalog_sent_to: str | None = None
        self._active: _ActiveSession | None = None
        self._last_stopped_session_id: str | None = None
        self._events: deque[ControlEvent] = deque(maxlen=event_limit)
        self._next_event_sequence = 0
        self._pairing_watchdog_interval_seconds = float(pairing_watchdog_interval_seconds)
        self._watchdog_stop = Event()
        self._watchdog_thread: Thread | None = None
        self._session_runtime_factory = session_runtime_factory
        self._environment_render_mode = environment_render_mode
        self._environment_controller = environment_controller

    def start(self, *, endpoint: str) -> PairingOffer:
        with self._lock:
            if self._started:
                renewed = self._reconcile_pairing_expiry_locked()
                return renewed if renewed is not None else self.pairing.current_offer()
            offer = self.pairing.start(endpoint=endpoint)
            self._started = True
            self._endpoint = endpoint
            self._catalog_sent_to = None
            self._last_stopped_session_id = None
            self._events.clear()
            self._next_event_sequence = 0
            self._emit(
                ControlEventType.COORDINATOR_READY,
                pairing_session_id=offer.pairing_session_id,
            )
            self._watchdog_stop.clear()
            thread = Thread(
                target=self._watch_pairing_expiry,
                name="telephone-pairing-watchdog",
                daemon=True,
            )
            self._watchdog_thread = thread
            thread.start()
            return offer

    def pairing_offer(self) -> PairingOffer:
        with self._lock:
            self._ensure_started()
            renewed = self._reconcile_pairing_expiry_locked()
            return renewed if renewed is not None else self.pairing.current_offer()

    def pair_app(
        self,
        *,
        pairing_session_id: str,
        secret: str,
        client_id: str,
    ) -> PairingCredential:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            credential = self.pairing.pair(
                pairing_session_id=pairing_session_id,
                secret=secret,
                client_id=client_id,
            )
            self._catalog_sent_to = None
            self._emit(
                ControlEventType.APP_PAIRED,
                pairing_session_id=credential.pairing_session_id,
                detail={"client_id": credential.client_id},
            )
        return credential

    def authenticate_app(self, credential: str, *, client_id: str) -> PairingCredential:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            authenticated = self.pairing.authenticate(credential)
            if not isinstance(client_id, str) or not hmac.compare_digest(
                client_id, authenticated.client_id
            ):
                raise AuthenticationError("Missing or invalid app credential.")
            return authenticated

    def get_catalog(self, credential: str) -> dict[str, Any]:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            authenticated = self.pairing.authenticate(credential)
            self._catalog_sent_to = authenticated.client_id
            self._emit(
                ControlEventType.CATALOG_SENT,
                pairing_session_id=authenticated.pairing_session_id,
                detail={"client_id": authenticated.client_id},
            )
            return self.catalog.as_dict()

    def start_session(self, credential: str, payload: object) -> SessionStarted:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            authenticated = self.pairing.authenticate(credential)
            if self._catalog_sent_to != authenticated.client_id:
                raise LifecycleError("The paired app must request the runtime catalog first.")
            self._emit(
                ControlEventType.START_SESSION_REQUESTED,
                pairing_session_id=authenticated.pairing_session_id,
                request_id=self._safe_request_id(payload),
            )
            try:
                config = validate_start_session(payload, self.catalog)
            except RequestValidationError as error:
                self._emit(
                    ControlEventType.SESSION_ERROR,
                    pairing_session_id=authenticated.pairing_session_id,
                    request_id=self._safe_request_id(payload),
                    detail={"code": "INVALID_REQUEST", "fields": list(error.field_errors)},
                )
                raise

            session_id = f"session-{secrets.token_hex(16)}"
            try:
                self.sessions.begin(session_id)
            except Exception:
                self._emit(
                    ControlEventType.SESSION_ERROR,
                    pairing_session_id=authenticated.pairing_session_id,
                    request_id=config.request_id,
                    detail={"code": "SESSION_BUSY"},
                )
                raise
            self._emit(
                ControlEventType.SESSION_STARTING,
                pairing_session_id=authenticated.pairing_session_id,
                session_id=session_id,
                request_id=config.request_id,
                detail={
                    "environment": config.environment,
                    "robot": config.robot,
                    "mode": config.mode.value,
                },
            )

            environment: TelephoneEnvironment | None = None
            runtime: SessionRuntime | None = None
            try:
                environment = make(
                    environment=config.environment,
                    robot=config.robot,
                    observations=list(config.observations),
                    render_mode=self._environment_render_mode,
                    max_episode_steps=None,
                    terminate_on_success=False,
                    controller=self._environment_controller,
                )
                environment.reset()
                if self._session_runtime_factory is not None:
                    runtime = self._session_runtime_factory(
                        environment=environment,
                        session_id=session_id,
                        credential=authenticated.token,
                        config=config,
                    )
                    runtime.start()
                self._active = _ActiveSession(
                    session_id=session_id,
                    config=config,
                    environment=environment,
                    runtime=runtime,
                )
                self.sessions.mark_running(session_id)
            except Exception as error:
                if runtime is not None:
                    try:
                        runtime.stop()
                    except Exception:
                        pass
                if environment is not None:
                    try:
                        environment.close()
                    except Exception:
                        pass
                self.sessions.abort(session_id)
                self._active = None
                self._emit(
                    ControlEventType.SESSION_ERROR,
                    pairing_session_id=authenticated.pairing_session_id,
                    session_id=session_id,
                    request_id=config.request_id,
                    detail={"code": "RUNTIME_START_FAILED"},
                )
                raise SessionStartError(
                    "Telephone could not start the requested session.",
                    hint="Check `telephone doctor` and retry the session.",
                ) from error

            self._emit(
                ControlEventType.SESSION_RUNNING,
                pairing_session_id=authenticated.pairing_session_id,
                session_id=session_id,
                request_id=config.request_id,
                detail={
                    "environment": config.environment,
                    "robot": config.robot,
                    "mode": config.mode.value,
                    "observations": list(config.observations),
                    **({} if runtime is None else {"transport": runtime.transport_descriptor()}),
                },
            )
            return SessionStarted(
                session_id=session_id,
                request_id=config.request_id,
                state=SessionState.RUNNING.value,
                environment=config.environment,
                robot=config.robot,
                mode=config.mode.value,
                transport=None if runtime is None else runtime.transport_descriptor(),
            )

    def stop_session(
        self,
        credential: str,
        *,
        session_id: str,
        reason: str = "app_request",
    ) -> None:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            authenticated = self.pairing.authenticate(credential)
            active = self._active
            if active is None:
                if session_id == self._last_stopped_session_id:
                    return
                raise LifecycleError("No environment session is active.")
            if active.session_id != session_id:
                raise AuthenticationError("The requested session is not owned by this app.")
            self._finish_active(
                active,
                pairing_session_id=authenticated.pairing_session_id,
                reason=reason,
            )

    def active_snapshot(self) -> ActiveSessionSnapshot | None:
        with self._lock:
            if self._active is None:
                return None
            return ActiveSessionSnapshot(
                session_id=self._active.session_id,
                config=self._active.config,
            )

    def clear_emergency_stop(self, credential: str, *, session_id: str) -> None:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            self.pairing.authenticate(credential)
            active = self._active
            if active is None or active.session_id != session_id:
                raise AuthenticationError("The requested session is not owned by this app.")
            if active.runtime is None:
                raise LifecycleError("The active session has no teleoperation runtime.")
            active.runtime.clear_emergency_stop()

    def configure_cameras(
        self,
        credential: str,
        *,
        session_id: str,
        camera_ids: tuple[str, ...],
        adjust_on_pc: bool,
    ) -> dict[str, Any]:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            self.pairing.authenticate(credential)
            active = self._active
            if active is None or active.session_id != session_id:
                raise AuthenticationError("The requested session is not owned by this app.")
            if active.runtime is None:
                raise LifecycleError("The active session has no teleoperation runtime.")
            selected = tuple(
                item for item in active.config.observations if item in {"front", "side", "top"}
            )
            if tuple(camera_ids) != selected:
                raise RequestValidationError(
                    "Camera configuration does not match START_SESSION.",
                    field_errors=(
                        {
                            "field": "payload.camera_ids",
                            "code": "selection_mismatch",
                            "message": "Must exactly match the selected camera observations.",
                            "allowed": list(selected),
                        },
                    ),
                )
            runtime = active.runtime
        configure = getattr(runtime, "configure_cameras", None)
        if configure is None:
            raise LifecycleError("The active runtime does not support camera configuration.")
        return configure(tuple(camera_ids), adjust_on_pc=adjust_on_pc)

    def process_gui_events(self) -> None:
        with self._lock:
            active = self._active
            runtime = None if active is None else active.runtime
        process = None if runtime is None else getattr(runtime, "process_gui_events", None)
        if process is not None:
            process()

    def recording_command(self, credential: str, *, session_id: str, command: str) -> None:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            self.pairing.authenticate(credential)
            active = self._active
            if active is None or active.session_id != session_id:
                raise AuthenticationError("The requested session is not owned by this app.")
            if active.config.mode.value != "record":
                raise LifecycleError("The active session is not in Record mode.")
            if active.runtime is None:
                raise LifecycleError("The active session has no recording runtime.")
            active.runtime.submit_recording_command(command)

    def execute_recording_command(
        self,
        credential: str,
        *,
        session_id: str,
        command: str,
        client_id: str,
        command_seq: int,
    ) -> dict[str, Any]:
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            authenticated = self.pairing.authenticate(credential)
            if not hmac.compare_digest(authenticated.client_id, client_id):
                raise AuthenticationError("The recording command client does not own this session.")
            active = self._active
            if active is None or active.session_id != session_id:
                raise AuthenticationError("The requested session is not owned by this app.")
            if active.config.mode.value != "record":
                raise LifecycleError("The active session is not in Record mode.")
            if active.runtime is None:
                raise LifecycleError("The active session has no recording runtime.")
            runtime = active.runtime
        execute = getattr(runtime, "execute_recording_command", None)
        if execute is None:
            raise LifecycleError("The active runtime does not support reliable recording commands.")
        return execute(command, client_id=client_id, command_seq=command_seq)

    def events(self, credential: str, *, after_sequence: int = -1) -> tuple[ControlEvent, ...]:
        if isinstance(after_sequence, bool) or not isinstance(after_sequence, int):
            raise ValueError("after_sequence must be an integer.")
        with self._lock:
            self._ensure_started()
            self._reconcile_pairing_expiry_locked()
            self.pairing.authenticate(credential)
            return tuple(item for item in self._events if item.sequence > after_sequence)

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self._started:
                self._reconcile_pairing_expiry_locked()
                self._reconcile_runtime_locked()
            active = self._active
            session = self.sessions.snapshot()
            return {
                "pairing": self.pairing.redacted_status(),
                "catalog_sent": self._catalog_sent_to is not None,
                "session": {"state": session.state.value, "id": session.session_id},
                "active_session": (
                    None
                    if active is None
                    else {
                        "id": active.session_id,
                        "environment": active.config.environment,
                        "robot": active.config.robot,
                        "mode": active.config.mode.value,
                        "observations": list(active.config.observations),
                        **({} if active.runtime is None else {"teleop": active.runtime.status()}),
                    }
                ),
            }

    def stop(self) -> None:
        watchdog_thread: Thread | None = None
        cleanup_error: Exception | None = None
        with self._lock:
            self._watchdog_stop.set()
            watchdog_thread = self._watchdog_thread
            self._watchdog_thread = None
            active = self._active
            pairing_status = self.pairing.redacted_status()
            try:
                if active is not None:
                    pairing_session_id = pairing_status["pairing_session_id"]
                    self._finish_active(
                        active,
                        pairing_session_id=(
                            pairing_session_id
                            if isinstance(pairing_session_id, str)
                            else "pairing-stopped-unknown"
                        ),
                        reason="coordinator_stop",
                    )
            except Exception as error:
                cleanup_error = error
            finally:
                self.sessions.abort_active()
                self._active = None
                self.pairing.stop()
                self._endpoint = None
                self._catalog_sent_to = None
                self._last_stopped_session_id = None
                self._started = False
        if watchdog_thread is not None and watchdog_thread is not current_thread():
            watchdog_thread.join(timeout=3.0)
            if watchdog_thread.is_alive():
                raise LifecycleError("Pairing watchdog did not stop within 3 seconds.")
        if cleanup_error is not None:
            raise cleanup_error

    def _finish_active(
        self,
        active: _ActiveSession,
        *,
        pairing_session_id: str,
        reason: str,
    ) -> None:
        self.sessions.begin_finish(active.session_id)
        self._emit(
            ControlEventType.SESSION_FINISHING,
            pairing_session_id=pairing_session_id,
            session_id=active.session_id,
            request_id=active.config.request_id,
            detail={"reason": reason},
        )
        close_error: Exception | None = None
        if active.runtime is not None:
            try:
                active.runtime.stop()
            except Exception as error:
                close_error = error
        try:
            active.environment.close()
        except Exception as error:
            if close_error is None:
                close_error = error
        finally:
            self.sessions.finish(active.session_id)
            self._active = None
            self._last_stopped_session_id = active.session_id
        self._emit(
            ControlEventType.SESSION_STOPPED,
            pairing_session_id=pairing_session_id,
            session_id=active.session_id,
            request_id=active.config.request_id,
            detail={"reason": reason},
        )
        if close_error is not None:
            raise close_error

    def _emit(
        self,
        event: ControlEventType,
        *,
        pairing_session_id: str,
        session_id: str | None = None,
        request_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self._events.append(
            ControlEvent(
                sequence=self._next_event_sequence,
                event=event,
                timestamp_ns=time.monotonic_ns(),
                pairing_session_id=pairing_session_id,
                session_id=session_id,
                request_id=request_id,
                detail={} if detail is None else detail,
            )
        )
        self._next_event_sequence += 1

    def _ensure_started(self) -> None:
        if not self._started:
            raise LifecycleError("Coordinator control plane is not running.")

    def _watch_pairing_expiry(self) -> None:
        while not self._watchdog_stop.wait(self._pairing_watchdog_interval_seconds):
            try:
                self.poll()
            except Exception:
                LOGGER.exception("Pairing expiry reconciliation failed.")

    def poll(self) -> None:
        """Reconcile time-based lifecycle changes without requiring an app request."""
        with self._lock:
            if self._started:
                self._reconcile_pairing_expiry_locked()
                self._reconcile_runtime_locked()

    def _reconcile_runtime_locked(self) -> None:
        active = self._active
        if active is None or active.runtime is None:
            return
        error_code: str | None = None
        reason: str | None = None
        try:
            active.runtime.raise_worker_error()
        except Exception:
            LOGGER.exception("Teleoperation runtime worker failed.")
            error_code = "RUNTIME_WORKER_FAILED"
            reason = "runtime_worker_failed"
        else:
            if not active.runtime.is_running():
                error_code = "RUNTIME_ENDED_UNEXPECTEDLY"
                reason = "runtime_ended_unexpectedly"
        if error_code is None or reason is None:
            return

        pairing_status = self.pairing.redacted_status()
        pairing_session_id = pairing_status["pairing_session_id"]
        self._emit(
            ControlEventType.SESSION_ERROR,
            pairing_session_id=(
                pairing_session_id if isinstance(pairing_session_id, str) else "pairing-runtime-error-unknown"
            ),
            session_id=active.session_id,
            request_id=active.config.request_id,
            detail={"code": error_code},
        )
        try:
            self._finish_active(
                active,
                pairing_session_id=(
                    pairing_session_id
                    if isinstance(pairing_session_id, str)
                    else "pairing-runtime-error-unknown"
                ),
                reason=reason,
            )
        except Exception:
            LOGGER.exception("Runtime cleanup failed after worker termination.")

    def _reconcile_pairing_expiry_locked(self) -> PairingOffer | None:
        expiration = self.pairing.expire_if_needed()
        if expiration.kind is PairingExpiryKind.NONE:
            return None

        if expiration.kind is PairingExpiryKind.CREDENTIAL and self._active is not None:
            try:
                self._finish_active(
                    self._active,
                    pairing_session_id=expiration.pairing_session_id or "pairing-expired-unknown",
                    reason="credential_expired",
                )
            except Exception:
                LOGGER.exception("Environment cleanup failed after the app credential expired.")

        endpoint = self._endpoint
        if endpoint is None:  # pragma: no cover - protected by the started lifecycle
            raise LifecycleError("Pairing endpoint is unavailable while the coordinator is running.")
        offer = self.pairing.start(endpoint=endpoint)
        self._catalog_sent_to = None
        self._last_stopped_session_id = None
        self._events.clear()
        self._next_event_sequence = 0
        self._emit(
            ControlEventType.COORDINATOR_READY,
            pairing_session_id=offer.pairing_session_id,
            detail={"reason": expiration.kind.value.lower()},
        )
        return offer

    @staticmethod
    def _safe_request_id(payload: object) -> str | None:
        if not isinstance(payload, dict):
            return None
        request_id = payload.get("request_id")
        if not isinstance(request_id, str):
            return None
        return request_id[:128]
