# Phase 2 Completion Report

- 상태: 완료
- 날짜: 2026-07-13
- 범위: 독립 실행 가능한 MuJoCo environment/robot core
- 다음 단계: 사용자 검증 후 Phase 3 시작

## 구현 결과

`telephone.environment.make()`로 생성할 수 있는 첫 공식 조합 `LiftCube-v0` + `Franka-v0`를 구현했다. 이 environment는 transport, dashboard, app protocol이나 LeRobot writer 없이 독립적으로 reset/step/render/close할 수 있다.

구현 범위:

- concrete task를 import하지 않는 `envs/base/` lifecycle, registry, spec, observation/render와 validation 계층
- task별 독립 package인 `envs/task/lift_cube/`
- 별도 robot registry와 `Franka-v0` capability/runtime
- environment/robot ID 및 capability compatibility 검사
- 7D base-frame Cartesian corrective action validation과 norm clipping
- MuJoCo Jacobian damped least-squares IK와 gravity-compensated joint PD
- normalized parallel gripper command (`0=open`, `1=closed`)
- 고정 순서 `(22,) float32` state
- `(256, 256, 3) uint8` HWC RGB front observation
- deterministic cube reset, explicit episode lifecycle와 task success/truncation
- headless, `rgb_array`, human render manager
- 외부 policy용 episode/task/robot metadata API
- packaged Franka XML/mesh/license와 LiftCube scene

## 구조와 경계

```text
src/telephone/
  environment.py
  envs/
    base/
      environment.py
      observation.py
      registry.py
      rendering.py
      specs.py
      validation.py
    task/
      lift_cube/
        environment.py
        observations.py
        scene.py
        assets/scene.xml
  robots/
    base.py
    registry.py
    franka.py
    assets/fr3/
  control/
    action_spec.py
    cartesian_controller.py
    joint_pd.py
    kinematics.py
    pose_utils.py
```

`envs/base`는 `envs/task`를 import하지 않는다. composition root만 built-in task를 등록하며 registry는 호출할 때마다 새 instance를 만든다. Environment는 robot runtime을 registry에서 주입받고 transport/dashboard/protocol을 import하지 않는다.

## 공개 계약

Action:

```text
[dx, dy, dz, drx, dry, drz, gripper]
```

- translation: 현재 EE에서 target까지 robot base frame 오차, meter
- rotation: `R_target @ R_current.T`의 base-frame rotation vector, radian
- gripper: `0=open`, `1=closed`
- translation 0.05 m, rotation 0.25 rad를 각각 vector norm으로 clip
- shape 오류와 NaN/Inf는 구체적 `ActionValidationError`
- clipping 여부와 원래 norm은 step info에 기록

State:

```text
arm q[0:7], arm dq[7:14], EE xyz[14:17], EE quaternion xyzw[17:21], gripper[21]
```

선택 가능한 observation은 `state`와 `front`이며 `state`는 필수, 기본값은 `state + front`다.

## Controller 결정

기본 runtime IK는 active MuJoCo model의 Jacobian을 사용한다. ROS가 source된 shell에서 PyPI Pinocchio와 ROS native EigenPy/Coal을 한 process에 섞을 때 발생할 수 있는 heap corruption을 기본 경로에서 제거하기 위한 결정이다. Pinocchio는 lazy optional control boundary로 남지만 ROS native overlay가 활성화된 process에서는 안전한 오류를 반환한다. 자세한 내용은 ADR 0003에 기록했다.

Scripted target tracking은 35 control step 후 다음 tolerance로 검증했다.

- Cartesian position error: `< 0.003 m`
- Cartesian orientation error: `< 0.006 rad`

## 검증 결과

### Automated tests와 static checks

```bash
python -m ruff check src tests
python -m ruff format --check src tests
PYTHONPATH=.:src PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  python -m pytest -q -p pytest_cov --cov=telephone --cov-report=term-missing
```

결과:

- Ruff check/format 통과
- 전체 40 tests 통과
- 전체 package line coverage 83%
- Phase 2 contract/environment test 19개 통과
- 실제 MuJoCo deterministic reset, action validation, clipping과 lifecycle 검증
- scripted position/orientation tracking tolerance 통과
- normalized gripper close/open 동작 통과
- EGL offscreen front RGB 생성과 `rgb_array` render 통과
- 기존 Phase 0 protocol과 Phase 1 coordinator/dashboard 회귀 테스트 통과

### Wheel과 package resource

```bash
python -m pip wheel --no-build-isolation --no-deps . \
  --wheel-dir /tmp/telephone-phase2-wheel
python -m pip install --no-deps --target /tmp/telephone-phase2-installed \
  /tmp/telephone-phase2-wheel/telephone-0.1.0.dev0-py3-none-any.whl
```

다른 working directory인 `/tmp`에서 설치된 wheel만 우선해 다음을 확인했다.

- catalog 조회
- packaged LiftCube scene과 Franka XML/mesh/license load
- default state/front observation reset
- zero action step와 MuJoCo IK convergence
- `pinocchio`, `lerobot` lazy import 유지

### Render validation

- headless/default front observation: 통과
- `rgb_array`: 실제 frame 반환 통과
- human viewer: 현재 IDE X display에서 viewer launch, running state와 한 번의 sync까지 확인

가상 X server 종료 과정에서 `GLXBadDrawable`이 출력되었으므로 desktop window teardown은 실제 desktop session에서 한 번 더 확인해야 한다. simulation, viewer launch와 sync 이전에는 오류가 없었다.

## 남은 위험과 결정

1. 실제 desktop에서 human viewer close 동작을 재확인해야 한다. headless와 RGB recording 경로는 검증됐다.
2. LiftCube task의 grasp/contact 성공률과 haptic용 contact 분류는 Phase 5 범위다. 이번 success는 cube 높이 조건만 정의한다.
3. Controller tolerance는 simulation scripted correction 기준이다. 실제 smartphone adapter, timeout과 safety hold는 Phase 4에서 별도로 검증한다.
4. legacy `main.py`, `franka_env`와 browser demo는 아직 제거하지 않았다. 새 runtime이 해당 기능을 대체하는 phase에서 정리한다.
5. root open-source license 선택은 아직 사용자 결정이 필요하다. 재사용한 Franka asset의 Apache-2.0 license는 wheel에 포함했다.

## Review checkpoint

이번 review 대상은 environment API, base-frame action/rotation 정의, state field 순서, `envs/base`와 task/robot 분리, MuJoCo runtime IK 결정이다. 승인 후 Phase 2를 완료로 바꾸고 Phase 3의 runtime catalog 및 app session 계약을 구현한다.
