# Phase 0 Repository Inventory

> 조사 기준: `main` branch, commit `4afb015`
>
> 목적: 기존 데모에서 재사용할 자산과 새 Telephone package에서 교체할 경계를 구현 전에 확정한다.

## 1. 현재 실행 흐름

현재 public entrypoint는 root의 `main.py` 하나다.

```text
main.py
  -> config_loader.py
  -> FrankaScene(MuJoCo model/data)
  -> JointPDController
  -> PinocchioKinematics
  -> PhoneTeleopState 또는 WebXRTeleopState
  -> TeleopPoseController
  -> TeleopWebServer
  -> 선택적 CloudflaredTunnel
  -> passive MuJoCo viewer loop
  -> 선택적 NPZ DemoRecorder
```

이 구조는 데모 실행에는 충분하지만 environment, transport, coordinator, dataset writer와 UI lifecycle이 한 process entrypoint에서 직접 결합되어 있다. 새 package에서는 이 orchestration을 coordinator와 session runner로 분리한다.

## 2. 현재 파일별 결정

| 현재 경로 | 현재 역할 | 결정 | 새 위치 또는 처리 |
|---|---|---|---|
| `main.py` | 모든 component 조립, CLI, tunnel, viewer loop | 교체 | `telephone.cli`, `telephone.coordinator`, `telephone.teleop`으로 분해 |
| `config_loader.py` | JSON merge와 dataclass 생성 | 개념만 재사용 | typed config와 profile store로 교체 |
| `franka_env/assets/xml/fr3/` | Franka MJCF, mesh, license | 재사용 | `src/telephone/assets/robots/franka/` package data |
| `franka_env/config.json` | controller, viewer, workspace tuning | 값 검증 후 재사용 | robot/environment typed defaults |
| `franka_env/config.py` | 데모 config dataclass | 교체 | public spec와 internal config 분리 |
| `franka_env/env/franka_scene.py` | MuJoCo model/data와 ID lookup | 로직 참고 | robot model과 task environment로 분리 구현 |
| `franka_env/control/joint_pd.py` | joint PD torque | 재사용 후보 | `telephone.control`에서 unit test 후 이식 |
| `franka_env/control/kinematics.py` | Pinocchio FK/IK와 ROS path 방어 | 재사용 후보 | import boundary 정리 후 `telephone.control`로 이식 |
| `franka_env/env/markers.py` | viewer marker helper | 재사용 후보 | viewer backend 내부 utility |
| `franka_env/env/mujoco_viewer.py` | passive viewer overlay | 선택적 재사용 | rendering backend로 격리 |
| `teleop_algo/controller.py` | phone target, IK, simulation과 NPZ 기록 결합 | 교체 | `PhoneActionAdapter`와 `TeleopRunner`로 분리 |
| `teleop_algo/phone_state.py` | iOS IMU velocity control | fallback 참고 | browser adapter로 한정; native pose contract와 혼합하지 않음 |
| `teleop_algo/webxr_state.py` | WebXR 상대 6DoF pose | 로직 참고 | common `TeleopSnapshot` adapter로 교체 |
| `teleop_algo/websocket.py` | 인증 없는 HTTP/WebSocket server | 교체 | pairing/auth가 포함된 transport implementation |
| `teleop_algo/recorder.py` | DIVAS-style NPZ recorder | 제거 | LeRobot writer로 교체 |
| `index.html` | iOS sensor page | fallback 자산으로 이식 | `telephone.web` package data |
| `index_webxr.html` | Android WebXR page | fallback 자산으로 이식 | `telephone.web` package data |

## 3. 재사용할 자산

### 3.1 Franka model

- 7 arm joint와 2 finger joint를 포함한다.
- arm actuator 7개와 tendon 기반 gripper actuator 1개가 있다.
- left/right finger body와 fingertip pad collision geom이 이미 존재한다.
- non-gripper link collision mesh가 존재한다.
- upstream `LICENSE`, `README.md`, `CHANGELOG.md`를 asset과 함께 보존한다.

따라서 robot body/finger contact 분류와 gripper actuation의 기반은 재사용할 수 있다. 다만 현재 collision geom에 semantic group metadata가 없으므로 새 robot adapter가 명시적으로 분류해야 한다.

### 3.2 검증 후 이식할 tuning

- joint PD gain과 torque limit
- control rate 250 Hz
- Cartesian position/orientation tracking gain
- workspace bounds
- viewer camera와 marker 값

이 값들은 새 action contract에 자동 승계하지 않는다. Phase 2의 tracking test와 safety limit 검토를 통과한 값만 typed default로 옮긴다.

### 3.3 Browser fallback

두 HTML은 device permission, calibration, clutch와 pose packet 구현을 참고할 수 있다. 새 protocol의 pairing, version, authentication, gripper, emergency stop과 haptic capability가 없으므로 그대로 public endpoint로 노출하지 않는다.

## 4. 현재 결손 기능

첫 release 요구사항과 비교했을 때 현재 데모에는 다음이 없다.

- 설치 가능한 `pyproject.toml`과 `src/telephone` package
- `telephone`, `telephone dashboard`, `telephone doctor` entrypoint
- environment/robot registry와 compatibility validation
- `LiftCube-v0` task object, success와 deterministic reset
- 7D Cartesian corrective action과 gripper command
- 22D state schema와 front offscreen RGB camera
- app runtime catalog와 session negotiation
- authenticated pairing과 versioned protocol
- native UDP full-duplex transport
- emergency-stop latch와 common safety state machine
- MuJoCo contact detector와 haptic mapper
- LeRobot episode writer/replay
- localhost admin dashboard와 persistent profile
- automated unit/integration/protocol tests

추가로 현재 config obstacle은 `contype=0`, `conaffinity=0`으로 생성되어 실제 collision이나 haptic 검증에 사용할 수 없다. 현재 scene에는 grasp task cube와 고정 front camera도 없다.

## 5. 확인된 기술 위험

### 5.1 Python path

현재 shell의 `PYTHONPATH`에는 ROS/ROS2 overlay가 포함되어 있어 직접 `import pinocchio`하면 `/opt/ros/humble` binding이 선택된다. 활성 conda environment의 Pinocchio를 사용하려면 ROS path를 제거해야 한다.

검증된 clean import 조건:

```bash
PYTHONNOUSERSITE=1 PYTHONPATH= python -c \
  "import numpy, mujoco, lerobot, pinocchio; print(numpy.__version__, mujoco.__version__, lerobot.__version__, pinocchio.__version__)"
```

설치된 console entrypoint가 shell을 다시 실행하게 만들지는 않는다. 대신 package import를 가볍게 유지하고 Pinocchio를 처음 요구하는 진단/control boundary에서 ROS shadowing을 감지해 명확히 실패하도록 한다.

### 5.2 Dependency metadata

> Phase 1 갱신: 아래 내용은 Phase 0 당시의 상태다. NumPy 2.2.6과 PyPI `pin==4.0.0` 조합 검증을 완료했으며 현재 기준은 `docs/adr/0002-python310-numpy2-baseline.md`다.

- `lerobot==0.4.4`는 Python 3.10을 지원한다.
- 현재 Pinocchio와 MuJoCo 경로는 NumPy 1.26.4에서 검증됐다.
- LeRobot이 요구하는 `rerun-sdk>=0.24`의 metadata는 NumPy 2를 요구한다.
- Rerun은 Telephone의 dataset writer에 필요하지 않다.

배포 결론은 `docs/adr/0001-runtime-dependency-boundary.md`에 기록한다.

### 5.3 LeRobot 0.4.4 timestamp

설치된 `LeRobotDataset.add_frame()`은 implementation상 `timestamp`를 처리하려 하지만, 실제 frame validator가 이를 extra feature로 거부한다. timestamp를 생략하면 `frame_index / fps`가 정상 기록된다. Telephone은 이를 LeRobot 표준 `timestamp`로 유지하고, 실제 action-applied monotonic time은 자동 auxiliary column `telephone.control_timestamp_ns`에 int64 shape `(1,)`로 저장한다. 이 방식은 LeRobot private episode buffer를 수정하지 않는다.

### 5.4 User-site Torch

현재 `torch==2.9.0+cu128`과 `torchvision==0.24.0+cu128`은 conda environment가 아니라 `/home/home/.local/`에서 import된다. 따라서 `PYTHONNOUSERSITE=1`에서는 `LeRobotDataset`을 import할 수 없다. 현재 probe는 이 설치 상태에서 API를 검증하지만, Phase 1 dependency lock과 release clean-install gate는 Torch가 environment 내부에 설치된 상태를 요구한다.

### 5.5 Video backend

256×256 AV1 MP4 encoding은 성공한다. 현재 자동 선택되는 TorchCodec decoder는 conda의 `torchcodec`과 user-site Torch binary가 맞지 않아 load에 실패한다. `video_backend="pyav"`를 create/load 양쪽에 명시하면 256×256 video round trip이 통과한다. LeRobot 0.4.4 adapter는 PyAV를 명시적으로 사용하고 upgrade 때 backend를 다시 검증한다.

16×16 AV1 test는 SVT-AV1 native encoder에서 floating-point exception을 일으켰다. 제품 기본 256×256은 정상이다. Phase 6 writer는 encoder에 넘기기 전에 해상도와 pixel format을 검증하고 공식 지원 해상도만 허용해야 한다. Native encoder failure가 coordinator까지 종료시키지 않도록 encoding failure boundary도 검토한다.

## 6. 목표 package 구조

```text
src/telephone/
  __init__.py
  cli.py
  coordinator/
  dashboard/
  diagnostics/
  environment/
  robots/
  control/
  protocol/
  teleop/
  haptics/
  transports/
  datasets/
  web/
  assets/
tests/
  unit/
  integration/
  protocol/
contracts/v1/
examples/
scripts/phase0/
```

Environment는 transport, app protocol과 dataset package를 import하지 않는다. Coordinator만 registry 결과를 이용해 environment, transport, runner와 writer lifecycle을 조립한다.

## 7. 기존 코드 제거 순서

1. Phase 1에서 package/CLI skeleton을 추가하되 기존 데모는 잠시 유지한다.
2. Phase 2에서 Franka asset과 control logic을 새 package로 이식하고 headless test를 만든다.
3. Phase 3~5에서 browser state/controller 기능을 common protocol/runner로 대체한다.
4. Phase 6에서 NPZ recorder를 LeRobot writer로 대체한다.
5. Phase 8 browser regression이 통과한 뒤 root HTML과 `teleop_algo`를 제거한다.
6. 새 environment/controller/viewer test가 통과한 뒤 `franka_env`와 `config_loader.py`를 제거한다.
7. bare `telephone`이 완성되면 root `main.py`를 제거하거나 얇은 migration 안내만 남긴다.

삭제는 새 경로의 대응 테스트가 생긴 뒤 수행한다. 기존 구조와 새 구조를 장기간 동시에 유지하는 compatibility layer는 만들지 않는다.
