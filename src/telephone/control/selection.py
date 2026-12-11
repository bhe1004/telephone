"""Choose the arm controller that turns corrective actions into joint torques.

Both controllers consume the same per-arm corrective action and report the same
diagnostic keys, so an environment can swap one for the other without changing
its action space or dataset format. The choice is recorded in episode metadata,
because replaying an episode under a different controller gives different
motion.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Protocol

from telephone.control.cartesian_controller import CartesianController
from telephone.control.cartesian_impedance import CartesianImpedanceController
from telephone.control.disturbance import DisturbanceEstimate
from telephone.envs.base.validation import ValidatedAction
from telephone.errors import ConfigurationError
from telephone.robots.base import MujocoRobotRuntime

#: Differential IK solved per action, tracked by a joint PD loop. The default:
#: stiff, precise free-space motion.
IK_PD = "ik_pd"
#: Torque-space Cartesian spring with no IK. Compliant in contact.
CARTESIAN_IMPEDANCE = "cartesian_impedance"
DEFAULT_CONTROLLER = IK_PD


class ArmController(Protocol):
    config: Any

    def reset(self) -> None: ...

    @property
    def disturbance(self) -> DisturbanceEstimate: ...

    def apply(
        self,
        action: ValidatedAction,
        *,
        physics_step_callback: Callable[[], None] | None = None,
    ) -> dict[str, float | bool | int | str]: ...

    # Stepwise form of ``apply`` for environments that step several arms at once.
    def begin(self, action: ValidatedAction) -> None: ...

    def physics_step(self, step_index: int) -> None: ...

    def after_physics_step(self, step_index: int) -> None: ...

    def finish(self) -> dict[str, float | bool | int | str]: ...


_FACTORIES: Mapping[str, Callable[[MujocoRobotRuntime], ArmController]] = {
    IK_PD: CartesianController,
    CARTESIAN_IMPEDANCE: CartesianImpedanceController,
}

CONTROLLER_IDS: tuple[str, ...] = tuple(_FACTORIES)


def validate_controller_id(controller_id: object) -> str:
    if not isinstance(controller_id, str) or controller_id not in _FACTORIES:
        raise ConfigurationError(
            f"Unknown arm controller {controller_id!r}.",
            hint=f"Available controllers: {list(CONTROLLER_IDS)}.",
        )
    return controller_id


def build_arm_controller(controller_id: str, robot: MujocoRobotRuntime) -> ArmController:
    return _FACTORIES[validate_controller_id(controller_id)](robot)


def controller_metadata(controller_id: str, controller: ArmController) -> dict[str, Any]:
    """Describe the controller in a JSON-safe form for episode metadata."""
    from dataclasses import asdict, is_dataclass

    config = asdict(controller.config) if is_dataclass(controller.config) else {}
    return {"id": controller_id, "config": _json_safe(config)}


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    tolist = getattr(value, "tolist", None)
    return tolist() if callable(tolist) else str(value)
