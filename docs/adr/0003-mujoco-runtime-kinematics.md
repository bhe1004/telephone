# ADR 0003: MuJoCo Runtime Kinematics Boundary

- 상태: Accepted for Phase 2
- 날짜: 2026-07-13
- 범위: MuJoCo environment의 Cartesian IK와 ROS/Pinocchio process boundary

## Context

Telephone의 첫 environment는 MuJoCo physics model로 실행되며 7D base-frame Cartesian corrective action을 Franka joint target으로 변환해야 한다. 기존 demo는 별도 Pinocchio MJCF model로 IK를 계산했다.

PyPI `pin==4.0.0`은 clean Python 3.10 environment에서 NumPy 2.2.6과 동작한다. 그러나 ROS가 source된 shell은 `PYTHONPATH`뿐 아니라 `LD_LIBRARY_PATH`에도 ABI가 다른 EigenPy와 Coal library를 추가한다. Python module path만 교정하거나 wheel library를 process 안에서 강제로 preload하면 import는 성공할 수 있지만 MuJoCo와 반복 실행 후 native heap corruption이 발생할 수 있다. 기본 teleoperation process에서 이 위험을 감수할 수 없다.

## Decision

1. `LiftCube-v0`의 실시간 IK는 active MuJoCo model/data와 `mj_jacBody`에서 구한 Jacobian을 사용한다.
2. pose error와 Jacobian은 모두 robot base/world가 일치하는 첫 scene의 base frame에서 계산한다.
3. damped least-squares task update와 nominal posture null-space update를 적용하고 XML joint limit으로 제한한다.
4. 계산된 joint target은 gravity-compensated joint PD와 XML actuator force limit을 통해 physics에 적용한다.
5. Pinocchio adapter는 `telephone.control.kinematics`의 lazy 경계로 유지하지만 기본 environment/controller는 import하지 않는다.
6. ROS native library path가 활성화된 process에서 Pinocchio import 요청은 native library를 강제로 섞지 않고 `ConfigurationError`로 거부한다.
7. 이 결정은 public 7D action 의미, 22D state 또는 dataset schema를 바꾸지 않는다.

## Consequences

- simulation scene과 IK가 같은 MuJoCo model을 사용하므로 joint order, frame과 asset drift가 사라진다.
- `import telephone`, catalog 조회와 기본 environment 실행은 Pinocchio를 import하지 않는다.
- ROS가 source된 개발 shell에서도 MuJoCo teleoperation core를 실행할 수 있다.
- 향후 실제 robot backend가 Pinocchio를 필요로 하면 clean process 또는 명시적인 worker boundary를 사용해야 한다.
- `pin==4.0.0` dependency 유지 여부는 실제 robot backend 범위가 확정되는 release hardening 단계에서 다시 검토한다.

## Verification

- ROS environment variable이 존재하는 shell에서 35회 Cartesian position/orientation correction 실행
- runtime 중 `pinocchio`가 `sys.modules`에 없는지 확인
- position error 3 mm 미만, orientation error 6 mrad 미만
- ROS native overlay가 있는 Pinocchio boundary가 명확한 `ConfigurationError`를 반환하는 unit test
