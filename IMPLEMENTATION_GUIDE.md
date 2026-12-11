# Telephone 구현 가이드

> 상태: 구현 기준 문서 1.0  
> 프로젝트명: `telephone`  
> 대상: 오픈소스 PC runtime과 유료 스마트폰 앱이 함께 구성하는 텔레오퍼레이션 및 데이터 수집 제품
> 실행 순서와 진행 상태: [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md)

## 1. 문서의 목적

이 문서는 현재 저장소의 기초 데모를 제품 수준의 `telephone` 패키지로 다시 구현하기 위한 기준이다. 구현 중 구조나 동작이 애매할 때는 이 문서를 우선한다.

Telephone은 스마트폰을 로봇 텔레오퍼레이션 장치로 사용하는 오픈소스 Python runtime이다. 첫 번째 공식 조합은 MuJoCo `LiftCube-v0` 환경과 `Franka-v0` 로봇이며, 다음 작업이 하나의 action/observation 계약을 공유해야 한다.

1. 스마트폰 텔레오퍼레이션
2. LeRobot 형식 데이터 수집과 replay
3. 수집된 schema를 사용하는 외부 policy와의 최소 연결

Telephone은 강화학습 framework나 policy 실행 framework가 아니다. 일반 사용자는 환경 객체, transport, runner를 직접 조립하지 않는다. 환경과 로봇, 저장할 observation만 고르면 Telephone이 앱 연결, teleoperation loop, LeRobot recording을 구성한다. `make/reset/step/render/close` 형태의 환경 API는 학습한 policy를 직접 연결하려는 고급 사용자를 위한 최소 integration contract로만 제공한다.

제품이 지향하는 사용 경험은 다음과 같다.

```bash
python -m pip install telephone
telephone
```

`telephone`은 environment를 즉시 생성하지 않고 coordinator와 로컬 관리 페이지를 시작한 뒤 pairing QR을 표시한다. 사용자는 앱에서 runtime에 연결하고 environment, robot, recording observation을 선택한 뒤 session을 시작한다. IP 주소 검색, 긴 CLI argument, JSON 직접 편집, 별도 서버나 tunnel 실행은 기본 경로에 포함하지 않는다.

## 2. 확정된 제품 결정

### 2.1 이름

- 배포 및 프로젝트 이름: `telephone`
- Python import: `import telephone as tel`
- CLI executable: `telephone`
- Telephone environment ID prefix: 필요 시 `Telephone/` 사용
- protocol 명칭: Telephone Protocol
- 사용자 설정 경로: `~/.config/telephone/`
- cache 경로: `~/.cache/telephone/`
- log 경로: 플랫폼 표준 user data 경로 아래 `telephone/logs/`

코드, 문서, 환경 ID에 `phone_mujoco`, `pm`, `PhoneMujoco`를 새 이름으로 사용하지 않는다.

### 2.2 기존 코드에 대한 정책

현재 코드는 참고 가능한 데모일 뿐 호환성 대상이 아니다.

- 기존 구조, 클래스, 함수, CLI를 자유롭게 변경하거나 삭제할 수 있다.
- 기존 `main.py` 실행 방식과 기존 recording 형식을 유지할 의무가 없다.
- MuJoCo XML, mesh, 검증된 제어 파라미터, sensor mapping처럼 가치 있는 부분만 선별적으로 가져온다.
- 새 구조에 맞지 않는 코드를 억지로 compatibility layer로 감싸지 않는다.
- 교체가 완료되기 전까지는 단계별 실행 가능 상태를 유지한다.
- 각 phase의 새 경로가 테스트를 통과한 뒤 대응하는 구 경로를 제거한다.

### 2.3 공개 프로젝트와 유료 앱의 경계

오픈소스 저장소가 제공하는 범위:

- Telephone Protocol 명세
- PC 측 discovery, pairing, transport runtime
- Telephone 환경 API
- teleoperation, LeRobot recording, replay, 외부 policy 연결용 환경 계약
- CLI, Python API, 진단 도구, 예제, 테스트
- 새로운 robot/task/transport를 추가하기 위한 extension API

유료 스마트폰 앱이 담당하는 범위:

- AR/device-motion tracking
- clutch, gripper, emergency stop UI
- runtime discovery와 QR pairing
- environment와 compatible robot 선택
- teleoperation/recording mode 선택
- teleoperation/recording observation, task, episode 수, dataset 이름 선택
- world camera 0~3대 선택과 PC camera setup 진입 여부 선택
- episode 시작, 완료, 재시도, 폐기
- 연결 품질과 tracking 상태 표시
- Telephone Protocol에 맞는 pose/event 전송

앱 내부 구현은 비공개일 수 있지만 wire protocol은 공개하고 versioning한다. 그래야 runtime과 앱의 버전 불일치를 진단할 수 있고 제3자가 새로운 client를 만들 수 있다.

### 2.4 품질 기준

Telephone은 연구용 코드이면서 동시에 유료 앱의 companion runtime이다. 다음은 부가 기능이 아니라 release requirement다.

- zero-configuration에 가까운 onboarding
- 예측 가능한 public API와 versioned schema
- 구체적이고 사용자가 해결 가능한 오류 메시지
- timeout, tracking loss, packet corruption, 재연결에 대한 안전한 동작
- thread, socket, viewer, child process의 확실한 종료
- deterministic test와 실제 MuJoCo integration test
- 기존 기능보다 구조적 명확성과 장기 유지보수성을 우선

## 3. 핵심 설계 원칙

### 3.1 하나의 환경 계약

Teleoperation, recording, replay와 외부 policy 연결은 모두 같은 Telephone 환경 구현을 사용한다. 작업별로 별도 simulation loop나 별도 observation 생성기를 만들지 않는다.

```text
WebSocket browser client ─┐
Native app UDP client ────┼─> TeleopSession ─> PhoneActionAdapter
Future client ────────────┘         ▲                    │
                                    │                    v
                              HapticState      Telephone Environment
                                    ▲               │          │
                                    │               │          └─> DatasetWriter
                              HapticMapper <─ ContactState
                                                    │
                                                    v
                                               observation

User Policy ── 7D action contract ─> 같은 Telephone Environment
```

### 3.2 의존성 방향

안쪽 계층은 바깥 계층을 import하지 않는다.

```text
CLI / public convenience API
    -> teleop runner, recorder
        -> envs, robots, datasets, transports
            -> control, protocol, observations, utils
                -> NumPy 중심의 순수 utility
```

금지되는 의존성:

- `envs`가 `transports`, WebSocket, UDP, Cloudflare, QR을 import
- `control`이 smartphone raw message를 해석
- `datasets`가 transport별 state를 해석
- core module import 시 viewer, lerobot, cloudflared를 강제로 요구

### 3.3 composition 우선

- 내부 runner는 environment, robot, session, adapter, writer를 주입받지만 일반 사용자 API에는 이 조립을 노출하지 않는다.
- 전역 mutable state를 사용하지 않는다.
- background worker는 latest-value container만 공유한다.
- lifecycle이 있는 객체는 `start/stop`과 context manager를 제공한다.
- optional dependency는 사용하는 기능의 경계에서만 import한다.

## 4. 목표 패키지 구조

초기 목표 구조는 다음과 같다. 실제 구현 중 작은 조정은 가능하지만 계층 책임은 유지한다.

```text
pyproject.toml
README.md
LICENSE
src/
  telephone/
    __init__.py
    make.py
    registry.py
    errors.py
    version.py

    envs/
      __init__.py
      base/
        __init__.py
        environment.py
        registry.py
        specs.py
        observation.py
        rendering.py
        validation.py
      task/
        __init__.py
        lift_cube/
          __init__.py
          environment.py
          scene.py
          observations.py
          assets/

    robots/
      __init__.py
      base.py
      franka.py
      registry.py

    control/
      __init__.py
      action_spec.py
      cartesian_controller.py
      joint_pd.py
      kinematics.py
      pose_utils.py

    protocol/
      __init__.py
      constants.py
      snapshot.py
      messages.py
      validation.py
      pairing.py

    teleop/
      __init__.py
      session.py
      action_adapter.py
      runner.py
      safety.py

    haptics/
      __init__.py
      contact_state.py
      mapper.py
      feedback.py

    transports/
      __init__.py
      base.py
      udp.py
      websocket.py
      discovery.py
      cloudflare.py

    coordinator/
      __init__.py
      server.py
      session_manager.py
      catalog.py
      session_config.py

    datasets/
      __init__.py
      schema.py
      writer.py
      local_writer.py
      lerobot_writer.py
      recorder.py
      replay.py

    diagnostics/
      __init__.py
      doctor.py
      report.py

    dashboard/
      __init__.py
      server.py
      settings.py
      static/

    cli/
      __init__.py
      main.py
      common.py

    web/
      index_ios.html
      index_webxr.html

    utils/
      timing.py
      thread_safe_latest.py
      validation.py

examples/
  01_test_env.py
  02_test_udp_receiver.py
  03_teleop_udp.py
  04_teleop_websocket.py
  05_record_lerobot.py
  06_replay_dataset.py
  07_connect_policy.py

tests/
  unit/
  integration/
  protocol/
  fixtures/
```

### 4.1 Environment package 규칙

`envs/base/`에는 모든 Telephone environment가 공유하는 계약과 구현만 둔다.

- `TelephoneEnvironment` 추상화와 lifecycle 계약
- environment registration/factory
- action/observation spec type
- 공통 validation과 render interface
- seed, reset, resource cleanup처럼 task에 독립적인 utility

`envs/task/`에는 실제 task environment를 task별 package로 구현한다. 첫 구현은 `envs/task/lift_cube/`이며 scene 구성, cube reset, task observation과 성공 조건을 소유한다.

의존성 규칙:

- `envs/base`는 `envs/task`를 import하지 않는다.
- `envs/task/<task>`는 `envs/base`, `robots`, `control`을 사용할 수 있다.
- task package끼리 직접 import하지 않는다. 공유가 필요해진 코드는 의미가 실제로 공통일 때만 `envs/base`로 올린다.
- task 등록 조립은 `envs/__init__.py` 또는 package composition root에서 수행하고 base registry가 concrete task를 알지 않게 한다.
- task 전용 XML, mesh, texture는 해당 task의 `assets/`에 둔다. 여러 task가 공유하는 robot asset은 `robots`가 소유한다.

모든 package data는 `importlib.resources`로 접근한다. 현재 working directory에 의존해 XML이나 HTML을 찾지 않는다.

## 5. 사용자 경험

### 5.1 설치 extras

기본 설치는 teleoperation과 LeRobot recording까지 포함한다. 데이터 수집이 핵심 기능이므로 사용자가 recording 직전에 별도 package를 설치하게 하지 않는다. browser fallback이나 개발 도구만 extras로 분리한다.

```bash
python -m pip install telephone
python -m pip install "telephone[web]"
python -m pip install "telephone[dev]"
```

첫 구현 기준은 Python 3.10을 유지하기 위해 `lerobot==0.4.4`로 고정한다. 이 release에는 별도의 `dataset` extra가 없으며 `LeRobotDataset`과 dataset 의존성이 기본 package에 포함된다. 다만 LeRobot import는 dataset module 경계까지 지연해 단순 진단이나 환경 목록 조회가 writer 초기화 문제로 실패하지 않게 한다. Telephone은 사용자의 ML framework를 설치하거나 선택하지 않는다.

### 5.2 첫 실행

```bash
telephone
```

Bare `telephone` command는 다음만 수행한다.

1. coordinator 시작
2. local discovery와 pairing endpoint 시작
3. PC 로컬 dashboard 시작
4. terminal에 pairing QR과 dashboard URL 표시
5. 앱의 session 설정 대기

이 시점에는 MuJoCo environment나 recorder를 만들지 않는다. 앱이 유효한 `START_SESSION` 요청을 보낸 뒤에만 필요한 environment, robot, observation pipeline과 writer를 구성한다. Session 종료 후 process를 재시작하지 않고 다시 앱 설정 대기 상태로 돌아간다.

### 5.3 앱의 session 설정

매 session에서 바꾸는 항목은 별도 Settings 메뉴가 아니라 앱의 Start 화면에 둔다.

- environment
- compatible robot
- `Teleoperation` 또는 `Record`
- Record mode의 observation 목록
- task 이름
- episode 수
- dataset 이름과 저장 profile
- haptics on/off

앱은 runtime이 제공한 catalog만 표시한다. Environment가 하나이고 compatible robot도 하나면 자동 선택한다. 이전에 성공한 안전한 session 설정을 기억하고 default observation을 제공해 사용자가 대부분 `Start`만 누르게 한다.

Session request example:

```json
{
  "type": "start_session",
  "protocol_version": 1,
  "session_config_version": 1,
  "request_id": "request-record-001",
  "environment": "LiftCube-v0",
  "robot": "Franka-v0",
  "mode": "record",
  "observations": ["state", "front"],
  "task": "Lift the cube",
  "episodes": 50,
  "dataset_profile": "default",
  "dataset_name": "franka_lift",
  "haptics_enabled": true
}
```

Runtime은 app이 보낸 ID를 신뢰하지 않고 compatibility, observation availability, dataset name, episode 범위와 profile 존재 여부를 검증한다.

### 5.4 PC 로컬 dashboard

드물게 변경하거나 보안·안전에 영향을 주는 설정은 PC의 localhost-only dashboard에서 관리한다.

- dataset 기본 root
- Hugging Face 계정/token과 upload 정책
- dataset destination profile
- custom environment/robot plugin
- MuJoCo asset과 camera 설정
- controller gain, workspace와 torque limit
- collision/haptic threshold와 debounce
- network, pairing, browser fallback, Cloudflare
- logs, version, diagnostics

Dashboard는 기본적으로 `127.0.0.1`에만 bind한다. Phone에는 local path, credential, token을 보내지 않고 `default`, `lab-server` 같은 저장 profile ID만 노출한다. 사용자가 YAML/JSON을 직접 편집하는 것은 developer 경로로만 둔다.

```bash
telephone dashboard
```

Bare `telephone`이 실행 중이면 같은 dashboard를 열고, 실행 중이 아니면 설정 전용 local process를 시작한다.

### 5.5 연결

기본 앱 연결 우선순위:

1. 같은 LAN에서 runtime 자동 발견
2. terminal/dashboard에 표시된 QR로 pairing
3. 고급 사용자를 위한 host/port 수동 입력
4. WebSocket 사용 시 선택적 Cloudflare Quick Tunnel

UDP에 Cloudflare를 적용하지 않는다. 외부 네트워크 연결은 WebSocket transport만 사용한다.

### 5.6 `telephone doctor`

`telephone doctor`는 설치나 session 시작 절차가 아니라 문제가 생겼을 때 사용하는 read-only 진단 명령이다. 설정을 변경하거나 environment를 장시간 실행하지 않는다.

```bash
telephone doctor
```

최소 검사:

- Python과 OS
- `telephone`, MuJoCo, NumPy, Pinocchio 버전
- MuJoCo model load와 headless step
- viewer 사용 가능 여부
- 기본 UDP/WebSocket port 충돌
- local IP와 firewall 가능성
- cloudflared 설치 여부
- 선택한 extras 설치 여부
- camera render shape/dtype
- writable config/cache/dataset 경로

진단 결과는 `PASS`, `WARN`, `FAIL`로 구분하고 각 실패에 바로 실행 가능한 해결 명령을 제공한다. `--json` 출력도 지원해 고객 지원에 활용한다. token, 개인 경로의 민감 정보, raw packet은 report에서 제거한다.

### 5.7 출력과 오류

Coordinator와 dashboard는 다음 정보를 보여준다.

- control rate와 timeout
- discovery 상태
- pairing QR와 dashboard URL
- app이 선택한 environment, robot, mode, observations
- device 연결/tracking/clutch 상태
- recording 경로와 episode 진행 상태

일반 사용자는 Python traceback을 먼저 보지 않아야 한다. 알려진 오류는 `TelephoneError` 하위의 구체적 예외로 변환하고 한 줄 원인, 해결 방법, `--verbose` 안내를 출력한다. 개발 모드에서는 원래 traceback을 보존한다.

## 6. 공개 API와 허용할 선택

### 6.1 일반 사용자의 선택 범위

일반 사용자는 Python API나 CLI argument로 session을 조립하지 않는다. PC에서 `telephone`을 실행하고 앱에서 다음만 선택한다.

Teleoperation mode:

1. environment
2. robot
3. observation(camera 0~3대 포함)

Record mode는 여기에 task, episode 수, dataset 이름/profile을 추가한다. Haptic on/off는 두 mode 모두에서 session preference로 제공한다.

Transport, port, session, action adapter, controller, runner, writer class는 Telephone coordinator가 자동으로 구성한다. 문제 진단을 위한 expert override는 둘 수 있지만 기본 문서와 onboarding 흐름에 노출하지 않는다.

### 6.2 목록 API

환경, 로봇, observation은 Telephone registry가 관리하고 coordinator가 앱에 catalog로 제공한다. Python 목록 API는 plugin 개발과 테스트를 위해 유지하지만 일반 사용자 onboarding에는 노출하지 않는다.

```python
import telephone as tel

print(tel.list_environments())
print(tel.list_robots(environment="LiftCube-v0"))
print(
    tel.list_observations(
        environment="LiftCube-v0",
        robot="Franka-v0",
    )
)
```

Environment와 robot을 분리해 등록하되 모든 조합을 허용하지 않는다. Environment는 필요한 robot capability를 선언하고 registry가 호환 조합만 보여준다.

### 6.3 내부 및 고급 API

`make_teleop_session`, raw transport, controller, recorder 조립 API는 내부/advanced API이며 최상위 package에 노출하지 않는다. 일반 사용자의 안정 entrypoint는 bare `telephone` coordinator와 앱의 versioned session protocol이다.

Policy 연결을 위해서는 `telephone.environment.make(...)` 형태의 최소 환경 factory만 별도로 안정화한다. Telephone은 model loader나 inference runner를 제공하지 않는다.

## 7. 환경 계약

### 7.1 Telephone environment API

이 API는 teleoperation을 시작하기 위한 기본 사용법이 아니라 외부 policy와 simulation을 직접 연결할 사용자를 위한 최소 계약이다. Gymnasium class를 상속하거나 Gymnasium package를 import하지 않는다.

```python
from telephone.environment import make

env = make(
    environment="LiftCube-v0",
    robot="Franka-v0",
    observations=["state", "front"],
    render_mode="human",
)
obs, info = env.reset(seed=seed, options=options)
obs, reward, terminated, truncated, info = env.step(action)
frame = env.render()
env.close()
```

추가 환경 API:

```python
env.get_ee_pose()
env.get_robot_state()
env.get_task_state()
env.zero_action()
env.is_success()
env.get_episode_metadata()
```

규칙:

- `reset(seed=...)`는 같은 seed와 options에서 동일한 초기 상태를 만든다.
- `step`은 `reset` 전 호출을 구체적 오류로 거부한다.
- episode 종료 후 추가 `step`은 자동 reset하지 않고 오류로 거부한다.
- `close`는 여러 번 호출해도 안전하다.
- environment는 viewer가 닫혔는지를 `info` 또는 runner-visible state로 제공한다.
- wall-clock pacing은 runner 책임이며 physics correctness는 environment 책임이다.
- reward와 success는 task class에 둔다.
- transport나 dataset에 따른 분기를 environment 안에 추가하지 않는다.

### 7.2 rendering

지원 mode:

- `render_mode=None`: viewer와 pixel render 없음
- `render_mode="human"`: passive viewer
- `render_mode="rgb_array"`: 고정 camera RGB frame

Dataset recording에 image가 필요하면 human viewer와 별개로 offscreen camera observation을 생성한다.
Session 시작 전에는 environment가 광고한 world camera 중 최대 3대까지 선택하고 pose를 확정할 수 있다.
선택 결과, image key, 해상도와 pose는 첫 episode 전에 고정되며 episode 도중 바뀌지 않는다.

Camera setup에서는 physics와 recorder를 시작하지 않는다. OpenCV HighGUI window에는 현재 선택한
camera의 실제 observation frame과 조작 안내를 표시하고, 별도 MuJoCo human viewer에는 전체 scene과
collision-free red camera position/forward marker를 표시한다. Keyboard 입력과 두 GUI event loop는 CLI
main thread가 처리하며, pose 변경 이벤트마다 active camera frame과 MuJoCo marker를 함께 갱신한다.
모든 camera를 확정하면 MuJoCo viewer와 선택 camera의 live mosaic를 유지한다. Live preview와 recorder는
같은 cached RGB frame을 사용하며 중복 렌더링하지 않는다. `PygameCameraWindow`는 fallback 구현으로
남아 있지만 현재 WebXR 실행 경로의 기본 backend는 아니다.

### 7.3 action 의미

첫 release의 action은 shape `(7,)`, dtype `np.float32`인 물리 단위 Cartesian corrective command다.

```text
[dx, dy, dz, drx, dry, drz, gripper]
```

- `dx:dz`: 현재 EE에서 target EE까지의 translation error, robot base frame, meter
- `drx:drz`: `R_target @ R_current.T`의 rotation vector, robot base frame, radian
- `gripper`: target gripper state, `0.0=open`, `1.0=closed`

Environment는 현재 pose에 bounded error를 합성해 이번 control interval의 target pose를 구성한다. 이 정의를 teleop, dataset, replay, policy에서 동일하게 사용한다.

기본 action bounds는 `ActionSpec`에 물리 단위로 정의하고 `env.action_spec`으로 노출한다. 구체적인 한계는 robot config에서 정하되 다음 조건을 만족한다.

- translation과 rotation은 component clip이 아니라 vector norm clip을 기본으로 한다.
- gripper만 `[0, 1]`로 clip한다.
- clipping 발생 여부와 원래 norm을 `info`에 기록한다.
- NaN, Inf, 잘못된 shape는 clip하지 않고 오류로 거부한다.
- 내부 계산 후 environment 경계에서 `float32`를 보장한다.

Normalized action이나 다른 action 표현을 사용하는 policy는 사용자 코드에서 이 계약으로 변환한다. Telephone은 model별 adapter를 추측해서 제공하지 않으며 environment action의 의미를 model마다 바꾸지 않는다.

### 7.4 observation catalog

사용자는 임의의 observation key를 작성하지 않고 현재 environment/robot 조합이 제공하는 catalog에서 고른다.

```python
@dataclass(frozen=True)
class ObservationOption:
    id: str
    dataset_key: str
    shape: tuple[int, ...]
    dtype: np.dtype
    description: str
    required: bool = False
    default: bool = False
```

첫 공식 `LiftCube-v0` + `Franka-v0` 조합의 목록:

| 선택 ID | LeRobot key | 기본값 | 의미 |
|---|---|---:|---|
| `state` | `observation.state` | 필수 | joint, EE pose, gripper state |
| `front` | `observation.images.front` | 선택됨 | environment front RGB camera |
| `side` | `observation.images.side` | 선택 | environment side RGB camera |
| `top` | `observation.images.top` | 선택 | environment top RGB camera |

세 world camera 중 0~3대를 선택할 수 있다. 향후 wrist camera가 실제 robot model에 구현되면
`wrist`처럼 catalog에 등록한다. 아직 생성할 수 없는 observation 이름을 미리 노출하지 않는다.

규칙:

- `state`는 첫 release에서 항상 저장한다.
- 사용자가 생략하면 default observation set인 `state + front`를 사용한다.
- action, timestamp, task, episode index, done 정보는 observation 선택과 무관하게 자동 저장한다.
- 지원하지 않는 ID는 가능한 observation 목록과 함께 즉시 오류를 낸다.
- observation 조합은 episode 도중 변경하지 않는다.
- 선택 결과와 각 schema는 dataset metadata에 저장한다.

Coordinator는 같은 catalog를 app과 dashboard에 제공한다. App은 선택한 environment/robot 조합에서 지원하는 항목만 표시하고 default와 required 상태를 그대로 반영한다.

### 7.5 observation schema

첫 release의 기본 선택(`state + front`) observation:

```python
{
    "observation.state": np.ndarray,
    "observation.images.front": np.ndarray,
}
```

실제 반환 dict에는 선택된 observation key만 포함한다. 단, 첫 release에서 `state`는 필수이므로 항상 존재한다.

`observation.state`의 순서는 고정한다.

```text
arm_joint_position[0:7]       7
arm_joint_velocity[0:7]       7
ee_position_base[0:3]         3
ee_quaternion_xyzw[0:4]       4
gripper_state[0:1]            1
--------------------------------
total                         22
```

State 규칙:

- shape `(22,)`
- dtype `np.float32`
- quaternion order는 항상 `xyzw`
- EE pose는 robot base frame
- field name, slice, unit을 `StateSchema`와 dataset metadata에 저장

Image 규칙:

- key: `observation.images.<camera_id>`
- dtype `np.uint8`
- layout HWC
- RGB
- environment instance 동안 고정 해상도
- 초기 기본 해상도는 `(256, 256, 3)`이며 config로 변경 가능
- camera intrinsics/extrinsics, name, resolution을 metadata에 저장

`env.observation_spec`은 실제 반환 값과 key, shape, dtype, range가 정확히 일치해야 한다. Gymnasium의 `Space` type 대신 Telephone의 immutable schema/spec dataclass를 사용한다.

## 8. Telephone Protocol

### 8.1 versioning

- 최초 wire protocol은 `protocol_version=1`이다.
- packet마다 version을 포함한다.
- major protocol이 다르면 packet을 적용하지 않고 사용자에게 app/runtime upgrade 안내를 표시한다.
- compatible optional field는 minor capability negotiation으로 처리한다.
- protocol fixture를 repository에 저장해 앱과 runtime의 contract test에 사용한다.

### 8.2 공통 snapshot

모든 transport raw message는 다음 immutable structure로 변환한다.

```python
@dataclass(frozen=True)
class TeleopSnapshot:
    protocol_version: int
    packet_seq: int
    pose_seq: int
    received_timestamp_ns: int
    source_timestamp_ns: int | None

    session_id: str
    session_active: bool
    clutch: bool
    emergency_stop: bool

    position_m: np.ndarray
    orientation_xyzw: np.ndarray

    gripper: float
    tracking_state: str
    event: str
```

Snapshot은 생성 시 deep-copy하거나 read-only array로 만들어 receiver thread와 simulation thread 사이의 변경을 방지한다.

Tracking state:

```text
TRACKING
PAUSED
STOPPED
ERROR
ARCORE_UNSUPPORTED
CAMERA_PERMISSION_REQUIRED
```

Event:

```text
POSE
SESSION_STARTED
SESSION_STOPPED
CLUTCH_PRESSED
CLUTCH_RELEASED
GRIPPER_CHANGED
ORIGIN_RESET
TRACKING_LOST
EMERGENCY_STOP
APP_BACKGROUND
```

### 8.3 packet validation

수신 순서는 `decode -> schema validate -> authentication -> sequence validate -> snapshot publish`로 고정한다.

검증 조건:

- packet byte-size upper bound
- UTF-8과 JSON object 여부
- 필수 field 존재와 예상 type
- 알 수 없는 enum 거부
- 모든 숫자가 finite
- position shape `(3,)`
- quaternion shape `(4,)`
- quaternion norm이 허용 범위 안에 있고 normalize 가능
- gripper `[0, 1]`
- protocol과 session 일치
- monotonic sequence
- source timestamp가 허용 가능한 범위

Malformed packet은 control loop를 중단하지 않는다. rate-limited warning과 metric만 남긴다. raw payload 전체를 기본 log에 기록하지 않는다.

### 8.4 pairing과 보안

공개 tunnel이나 같은 LAN의 다른 process가 robot command를 주입할 수 없도록 pairing을 transport와 별개의 공통 기능으로 둔다.

Production 기본값:

- runtime 시작마다 cryptographically random session ID와 one-time pairing secret 생성
- QR에는 protocol version, endpoint, session ID, 만료 시간, secret을 포함
- pairing 성공 후 short-lived session credential 발급
- packet은 session ID와 sequence로 다른 session/replay packet을 거부
- WebSocket은 token 없이 control channel을 열지 않음
- public tunnel에서는 secure WebSocket만 허용
- payload size와 connection/packet rate 제한
- secret과 credential은 log나 support report에서 redaction

UDP payload authentication은 ADR 0005에서 다음과 같이 고정한다.

- message type별 고정 field order를 typed binary preimage로 encode
- integer는 big-endian uint64, float는 finite big-endian IEEE-754 float64, string은 uint32 length + UTF-8
- nullable timestamp는 presence byte를 사용하고 `-0.0`은 `+0.0`으로 normalize
- `session_key = HMAC-SHA256(credential, "telephone-udp-v1:" + session_id)`
- `auth_tag = HMAC-SHA256(session_key, typed_preimage)`의 lowercase hex
- control wire type `udp_control`, feedback wire type `udp_haptic`
- sequence/timestamp는 signed 64-bit non-negative integer

`contracts/v1/fixtures/udp_control.valid.json`과 `udp_haptic.valid.json` 및
`contracts/v1/conformance/udp_hmac_vectors.json`의 4개 golden vector를 native app도 실행한다. 전체
fixture 기대 결과는 `android_conformance_manifest.json`에 있고 Android-generated 결과는
`scripts/phase7/run_android_conformance.py`로 검사한다. 현재 인증 없는 UDP developer mode는 제공하지
않는다.

### 8.5 Runtime catalog와 session negotiation

Pairing 후 runtime은 app에 현재 설치 상태에서 실제로 생성 가능한 catalog를 보낸다.

```python
@dataclass(frozen=True)
class RuntimeCatalog:
    environments: tuple[EnvironmentDescriptor, ...]
    robots: tuple[RobotDescriptor, ...]
    compatible_pairs: tuple[tuple[str, str], ...]
    observations_by_pair: Mapping[tuple[str, str], tuple[ObservationOption, ...]]
    dataset_profiles: tuple[str, ...]
    capabilities: RuntimeCapabilities
```

Phone에는 secret, local filesystem path, controller gain 같은 admin setting을 포함하지 않는다.

Session lifecycle:

```text
COORDINATOR_READY
    -> APP_PAIRED
    -> CATALOG_SENT
    -> START_SESSION_REQUESTED
    -> SESSION_STARTING
    -> SESSION_RUNNING
    -> SESSION_FINISHING
    -> SESSION_STOPPED
    -> paired idle state
```

`START_SESSION`은 최소한 environment, robot, mode를 포함하고 record mode에서 observations, task, episodes, dataset profile/name을 포함한다. Runtime validation이 실패하면 process를 종료하지 않고 field별 오류와 가능한 선택지를 app에 반환한다.

Session configuration은 protocol version과 별도로 `session_config_version`을 갖는다. 같은 app/runtime 연결에서 session을 여러 번 시작할 수 있지만 동시에 active session은 하나만 허용한다.

Runtime catalog는 계획된 기능이 아니라 현재 process가 실제 제공하는 capability만 보낸다. 따라서 Phase 3의 in-process mock control plane에서는 `transports`와 `haptic_modes`가 빈 목록이며, 실제 UDP transport와 haptic feedback이 구현되는 Phase 4와 Phase 5에서 각각 capability를 추가한다.

Pairing offer가 만료되면 runtime은 process 재시작 없이 새 one-time offer를 발급한다. Credential이 active session 도중 만료되면 environment를 먼저 안전 종료하고 기존 credential을 폐기한 뒤 새 offer를 발급한다. `haptic_modes`가 비어 있을 때 `haptics_enabled=true` 요청은 field-level capability 오류로 거부한다.

### 8.6 양방향 haptic state

Telephone Protocol은 app에서 runtime으로 보내는 control뿐 아니라 runtime에서 app으로 보내는 haptic state도 지원한다. Haptic은 학습 observation이나 safety command가 아니라 teleoperation feedback channel이다.

첫 release는 다음 세 state만 정의한다.

```text
NONE
BODY_COLLISION
GRASP_HOLD
```

우선순위는 `BODY_COLLISION > GRASP_HOLD > NONE`이다. 여기서 `BODY_COLLISION`은 이름과 달리 팔뿐 아니라 hand/finger의 외부 충돌과 MuJoCo가 생성한 robot self-collision까지 포함하는 v1의 일반 robot collision mode다. 일반 충돌과 grasp가 동시에 감지되면 앱은 collision pattern만 재생한다. 지속 진동 위에 pulse를 겹쳐도 사용자가 구분하기 어렵기 때문이다.

Outbound packet:

```python
@dataclass(frozen=True)
class HapticState:
    protocol_version: int
    session_id: str
    feedback_seq: int
    source_timestamp_ns: int
    mode: str
    intensity: float
    ttl_ms: int
```

JSON example:

```json
{
  "type": "haptic_state",
  "protocol_version": 1,
  "session_id": "a83f...",
  "feedback_seq": 281,
  "source_timestamp_ns": 123456789012345,
  "mode": "GRASP_HOLD",
  "intensity": 0.5,
  "ttl_ms": 250
}
```

위 `haptic_state`는 transport-independent 내부 state다. UDP wire에서는 type을 `udp_haptic`으로 바꾸고 ADR 0005의 `auth_tag`를 추가한다.

전송 규칙:

- state transition은 즉시 전송
- state가 유지되는 동안 bounded heartbeat로 반복 전송
- app은 packet 수신 때마다 vibration을 새로 시작하지 않고 mode transition에서 effect lifecycle을 변경
- `ttl_ms` 안에 새 feedback을 받지 못하면 app은 vibration을 무조건 중지
- disconnect, session stop, app background에서도 vibration을 즉시 중지
- haptic packet loss는 robot control이나 simulation을 중단하지 않음
- haptic state에는 raw MuJoCo contact array를 포함하지 않음
- app은 pairing 시 haptic 지원 여부를 capability로 알림
- `intensity`는 finite `[0, 1]` normalized hint이며 물리적인 force나 actuator amplitude 단위가 아님
- `NONE`은 `intensity=0`, active mode는 `intensity>0`

Haptic mode의 앱 표현:

- `BODY_COLLISION`: mode가 유지되는 동안 지속 진동
- `GRASP_HOLD`: mode가 유지되는 동안 짧은 진동 pulse를 일정한 간격으로 반복
- `NONE`: 진행 중인 모든 haptic effect 중지

초기 native app 기본값:

```text
BODY_COLLISION: continuous effect, normalized intensity를 지원 actuator amplitude로 mapping
GRASP_HOLD: 40 ms pulse, 300 ms period
```

Runtime은 contact force를 threshold, clamp와 smoothing을 거친 normalized intensity로 변환한다. 앱은 이 값을 기기 capability에 맞게 적용하며 raw force나 left/right spatial 표현을 제품 계약으로 해석하지 않는다.

WebXR Vibration API에는 amplitude가 없으므로 intensity를 bounded on/off duty cycle과 pulse duration으로 근사한다. Native Android 앱은 `hasAmplitudeControl()`을 확인한 뒤 amplitude로 적용하고 미지원 기기에서는 같은 timing fallback을 사용한다. 모든 client는 mode와 무관하게 TTL 만료, disconnect, background에서 즉시 effect를 중지한다.

## 9. Transport

### 9.1 공통 인터페이스

```python
class TeleopSession(Protocol):
    def start(self) -> None: ...
    def latest_command(self) -> TeleopSnapshot | None: ...
    def send_haptic(self, state: HapticState) -> None: ...
    def is_timed_out(self) -> bool: ...
    def stop(self) -> None: ...
    def clear_emergency_stop(self) -> None: ...
```

공통 규칙:

- `start`와 `stop`은 idempotent
- context manager 지원
- network receive는 background worker에서 수행
- haptic send는 simulation thread를 block하지 않음
- `ThreadSafeLatest[TeleopSnapshot]` 하나만 유지
- unbounded queue 금지
- session이 수신한 emergency stop은 latch
- worker 예외는 저장해 runner가 명확한 error로 확인 가능
- stop 시 socket close, thread join에 제한 시간을 둠
- daemon thread에만 의존해 종료하지 않음

### 9.2 UDP

초기 사양:

- UDP unicast
- UTF-8 JSON
- bind `0.0.0.0:5555`
- expected rate 50 Hz, 100 Hz burst 허용
- timeout 0.2 s
- latest packet only
- validated app endpoint로 haptic state reply
- graceful shutdown

Sequence 규칙:

- `packet_seq`: 전송 packet마다 증가
- `pose_seq`: 실제 새 pose마다 증가
- 현재 session에서 `packet_seq <= last_packet_seq`는 stale
- 인증된 `SESSION_STARTED`만 sequence reset 가능
- 중복 pose는 event/gripper/heartbeat 갱신에 사용할 수 있지만 새 pose target으로 적용하지 않음

UDP packet schema와 mock sender는 versioned fixture를 공유한다. receiver test는 실제 localhost socket을 사용하되 시간 제어가 필요한 logic은 fake clock으로 unit test한다.

UDP haptic은 별도 임의 주소로 보내지 않고 인증된 최신 control packet의 source endpoint 또는 pairing에서 합의한 feedback endpoint로만 전송한다. Session ID와 credential이 바뀌면 이전 endpoint로 feedback을 보내지 않는다.

### 9.3 WebSocket/browser

지원 client:

- Android WebXR test adapter: 현재 구현
- iOS browser sensor fallback: Phase 8 예정

HTML은 package data로 제공하고 local HTTP server가 serving한다. browser별 raw message를 각각 adapter에서 `TeleopSnapshot`으로 변환한다. controller와 runner에는 browser별 분기를 넣지 않는다.

Galaxy WebXR는 native app 제작 전 공통 runtime을 실제 기기로 검증하는 정식 test adapter다.
제거된 legacy demo와 독립적으로 Coordinator가 선택한 `LiftCube-v0 + Franka-v0`,
`PhoneActionAdapter`와 `TeleopRunner`를 그대로 사용한다. `telephone webxr`는 현재 catalog의 첫
compatible pair로 in-process test client session을 만들지만 runner와 recorder는 browser가 camera
0~3대와 PC 조정 여부를 제출하고 setup이 끝난 뒤에만 시작한다. Phase 7 native app은 별도의 app-only
QR, pinned WSS와 reliable native command schema를 사용한다. WebXR camera message는 test adapter
전용이며 native protocol로 통합하거나 복제하지 않는다.

기능:

- Start Sensors / Start AR
- Calibrate / Zero
- Hold to Control
- gripper와 emergency stop
- reconnect와 connection status
- camera 0~3대 선택과 순차 PC pose setup
- selected camera live mosaic
- 동일 connection의 양방향 haptic state
- local HTTP/WebSocket
- 선택적 Cloudflare Quick Tunnel

브라우저 fallback도 앱과 같은 safety gate, snapshot validation, action adapter를 사용한다.

### 9.4 Cloudflare

Cloudflare Quick Tunnel은 WebSocket에서만 선택적으로 사용한다.

`CloudflaredTunnel` 책임:

- executable 검사
- subprocess 시작
- `trycloudflare.com` URL 추출
- start timeout
- bounded recent output
- terminate 후 제한 시간 내 종료하지 않으면 kill
- QR endpoint 생성
- process exit code와 원인 보고

subprocess는 runner의 `try/finally` 안에서 정리한다. tunnel URL이 공개 control endpoint가 되므로 인증 없는 WebSocket control을 절대 허용하지 않는다.

### 9.5 discovery

LAN discovery는 transport와 분리한다. mDNS/DNS-SD를 우선 후보로 하되 플랫폼 호환성과 의존성을 검증한 뒤 확정한다.

Service advertisement에는 secret을 넣지 않고 다음만 제공한다.

- runtime display name
- protocol version
- supported transport
- host/port
- pairing 필요 여부
- environment summary

Discovery가 실패해도 QR과 manual endpoint로 연결 가능해야 한다.

## 10. Contact detection과 HapticMapper

Haptic feedback은 environment contact 계산과 phone transport를 직접 연결하지 않는다.

```text
MuJoCo contacts
    -> RobotContactDetector
    -> RobotContactState
    -> HapticMapper
    -> HapticState
    -> TeleopSession.send_haptic()
```

내부 state:

```python
@dataclass(frozen=True)
class RobotContactState:
    body_collision: bool
    grasp_hold: bool
```

### 10.1 일반 robot collision

`body_collision=True` 조건:

- robot의 arm, hand 또는 finger collision geom과 외부 environment/task geom 사이의 active contact
- MuJoCo collision filtering을 통과해 실제 생성된 서로 다른 robot geom 사이의 self-contact
- graspable object와의 finger contact가 아직 stable bilateral grasp로 확정되지 않은 상태
- 실제 contact normal force가 configured on-threshold 이상
- configured debounce duration 이상 유지

Robot model은 collision geom을 최소한 `body`, `left_finger`, `right_finger` group으로 등록한다. 다음만 일반 충돌에서 제외한다.

- debounce와 closing-command 조건을 통과해 확정된 왼쪽/오른쪽 finger의 동일 graspable object 접촉
- model의 `<exclude>` 또는 parent filtering으로 MuJoCo contact 자체가 생성되지 않는 정상 self-contact pair
- 고정 base와 mounting surface의 정상 접촉
- inactive contact 또는 force가 threshold 미만인 contact

한쪽 finger만 cube에 닿거나 gripper가 열린 상태에서 양쪽 finger가 cube에 닿는 것은 grasp가 아니라 collision이다. 확정된 grasp 도중 다른 link/finger가 table 또는 다른 물체와 접촉하면 collision이 우선한다.

Collision 종료에는 더 낮은 off-threshold와 release debounce를 사용해 경계에서 지속 진동이 빠르게 켜지고 꺼지지 않게 한다.

### 10.2 Grasp hold

`grasp_hold=True` 조건:

- left finger와 right finger가 같은 graspable object에 접촉
- 양쪽 contact가 각각 configured force threshold 이상
- gripper command/state가 closing 또는 closed
- configured debounce duration 이상 유지

한쪽 finger만 닿았거나 두 finger가 서로 다른 물체에 닿으면 grasp로 판정하지 않고 일반 collision 후보로 처리한다. 한쪽 contact가 잠깐 사라지는 solver chatter에는 release debounce를 적용하되 실제 놓침은 빠르게 반영한다.

### 10.3 Mapping과 우선순위

```python
if contact.body_collision:
    mode = "BODY_COLLISION"
elif contact.grasp_hold:
    mode = "GRASP_HOLD"
else:
    mode = "NONE"
```

Contact detection은 physics/control rate에서 실행할 수 있지만 network packet이나 vibration command를 매 physics step 생성하지 않는다. `HapticMapper`는 state transition을 즉시 publish하고 유지 state는 heartbeat 주기로만 갱신한다.

지속 진동은 phone IMU/pose tracking을 교란할 수 있으므로 다음을 release test로 확인한다.

- haptic off/on 상태의 phone pose noise 비교
- 몸체 충돌 지속 진동 중 target jitter
- grasp pulse가 clutch-relative pose에 미치는 영향
- 지원 기기별 vibration onset/stop latency

App에는 haptics on/off 설정을 제공한다. Tracking 품질이 임계치 아래로 떨어졌을 때 haptic을 자동으로 끌지는 제품 실험 후 결정하고 ADR로 기록한다.

Haptic state는 기본 LeRobot observation에 포함하지 않는다. 향후 사용자가 명시적으로 선택한 경우에만 auxiliary event로 기록할 수 있다.

## 11. PhoneActionAdapter

`PhoneActionAdapter`는 snapshot을 environment action으로 변환하는 유일한 계층이다.

책임:

- phone frame에서 robot base frame으로 좌표 변환
- translation/rotation scale
- quaternion normalize와 relative rotation 계산
- clutch edge 검출
- robot reference EE pose 저장
- phone reference pose 처리
- workspace와 relative motion limit
- target pose에서 현재 EE 기준 7D corrective action 생성
- gripper 처리
- timeout/tracking/session/e-stop safety decision

### 11.1 clutch 의미

앱 pose는 매 control step delta가 아니라 clutch 기준 누적 상대 pose다.

`false -> true` edge:

1. 현재 robot EE pose를 `robot_reference_pose`로 저장
2. 현재 phone pose를 `phone_reference_pose`로 저장하거나 앱이 identity-relative pose를 보낸 경우 identity 검증
3. 첫 action의 translation과 rotation이 거의 zero인지 보장

clutch 유지 중:

```text
mapped_relative_phone_pose = map(current_phone_pose * phone_reference^-1)
robot_target_pose = mapped_relative_phone_pose * robot_reference_pose
action = pose_error(current_robot_pose, robot_target_pose)
```

clutch release:

- 새로운 phone pose target을 적용하지 않음
- 기본 정책은 `env.zero_action()`으로 현재 EE pose hold
- gripper state는 clutch와 독립적으로 갱신 가능

re-clutch:

- 현재 robot EE pose로 reference를 다시 잡음
- 이전 clutch target으로 점프하지 않음

### 11.2 configuration

다음 값은 typed config로 관리하고 하드코딩하지 않는다.

```yaml
phone_to_robot_rotation:
  - [0.0, 0.0, -1.0]
  - [-1.0, 0.0, 0.0]
  - [0.0, 1.0, 0.0]
translation_scale: 1.0
rotation_scale: 1.0
max_translation_m: 0.25
max_rotation_rad: 1.57
packet_timeout_s: 0.2
timeout_policy: hold
```

Matrix orthogonality/determinant와 모든 limit은 config load 시 검증한다. 잘못된 config를 control loop까지 전달하지 않는다.

## 12. Safety state machine

Pose command는 다음이 모두 참일 때만 적용한다.

```text
environment active
AND session active
AND clutch true
AND tracking == TRACKING
AND session not timed out
AND valid authenticated snapshot exists
AND emergency-stop latch false
```

State:

```text
DISCONNECTED -> CONNECTED -> READY -> CONTROLLING
      ^              |          |          |
      |              v          v          v
      +---------- PAUSED <--- TIMEOUT    E_STOPPED
```

행동 규칙:

- no packet/timeout: clutch를 내부 false로 만들고 현재 pose hold
- tracking invalid: pose 적용 중지, re-clutch 요구
- app background: pose 적용 중지, re-clutch 요구
- session stopped: pose 적용 중지, reference 삭제
- emergency stop: 즉시 latch하고 zero/hold safe action
- 정상 packet 수신만으로 emergency stop을 해제하지 않음
- explicit clear 후에도 clutch release 상태에서 다시 시작
- environment reset 시 e-stop 해제 여부는 명시적 option으로 결정하며 기본은 유지

Viewer와 CLI에 safety state와 이유를 표시한다. `hold`가 robot/controller별로 무엇을 의미하는지 구현과 문서에 명시한다.

## 13. TeleopRunner

Runner loop의 논리적 순서:

```python
session.start()
obs, info = env.reset()
adapter.reset(env)
haptic_mapper.reset()

while env_is_active:
    step_start = clock.now()
    snapshot = session.latest_command()
    action = adapter.action(snapshot, env)
    previous_obs = obs
    obs, reward, terminated, truncated, info = env.step(action)
    contact = env.get_contact_state()
    haptic = haptic_mapper.update(contact)
    if haptic is not None:
        session.send_haptic(haptic)
    recorder.add_transition(previous_obs, action, reward, terminated, truncated, info)
    pace_to_control_rate(step_start)
```

규칙:

- 일정한 monotonic clock 기반 control rate
- 매 step 한 번만 latest command 조회
- stale action queue 금지
- session receive/send rate와 simulation rate를 분리
- haptic state가 변하지 않았으면 매 step packet을 보내지 않음
- 종료 직전에 `NONE` haptic을 best-effort로 전송
- viewer 종료, `KeyboardInterrupt`, session worker failure를 구분
- exception 여부와 관계없이 writer, session, env, tunnel 순서로 정리
- cleanup 중 한 실패가 다른 cleanup을 막지 않음
- recorder finalize 또는 resource cleanup 실패는 worker 내부에 숨기지 않고 coordinator/CLI까지 전파
- CLI는 writer finalize 성공이 확인된 뒤에만 `Dataset finalized.`를 출력
- overruns와 packet age를 metric으로 기록

Coordinator가 app session을 위해 생성한 environment, session, writer의 lifecycle을 모두 소유하고 닫는다. 외부 policy용 environment factory는 사용자가 `close()` 또는 context manager로 닫는다.

## 14. Dataset recording

Recording은 별도의 environment 구성 작업이 아니라 observation을 선택한 teleoperation이다. 사용자는 앱에서 Record mode, environment, robot, observation 목록과 dataset 정보를 지정한다. Telephone coordinator가 session, adapter, runner, LeRobot writer를 생성하고 episode lifecycle을 관리한다.

`observations`를 생략하면 해당 조합의 default catalog를 사용한다. LeRobot은 첫 release의 기본 recording 형식이며 format 선택 UI를 노출하지 않는다.

첫 release의 canonical action/observation/recording frequency는 30 Hz다. 이는 실제 policy
inference가 낼 수 있는 주기와 dataset action 간격을 일치시키기 위한 제품 계약이다. Record
mode에서 더 빠른 teleoperation step을 실행한 뒤 일부 frame만 sampling하지 않는다. 한 dataset
frame은 정확히 한 environment action boundary에 대응해야 한다. Phone/WebXR pose packet은 더
빠르게 수신할 수 있지만 runner는 각 30 Hz boundary에서 최신 유효 snapshot 하나만 사용한다.

첫 MuJoCo environment는 600 Hz physics timestep(`1 / 600`초)과 action당 20 physics substep을
사용하여 environment step 하나를 정확히 `1 / 30`초로 만든다. 따라서 LeRobot 표준 timestamp,
recorded action 간격과 replay step 간격이 동일하다. 이 변경은 controller/contact threshold와
조작감을 포함한 전체 자동 회귀 검증을 통과했다.

### 14.1 writer interface

```python
class DatasetWriter(Protocol):
    def start_episode(self, task: str, metadata: dict) -> None: ...
    def add_frame(
        self,
        observation: dict,
        action: np.ndarray,
        control_timestamp_ns: int,
        segment_index: int,
        reward: float,
        terminated: bool,
        truncated: bool,
        success: bool,
    ) -> None: ...
    def finish_episode(self, metadata: dict) -> None: ...
    def abort_episode(self) -> None: ...
    def close(self) -> None: ...
```

LeRobot import와 API 호출은 `lerobot_writer.py` 한 파일에 격리한다. core recorder는 LeRobot을 import하지 않는다. LeRobot은 표준 설치 dependency지만 API 변화가 전체 runtime import를 깨뜨리지 않도록 경계는 유지한다.

### 14.2 frame alignment

Frame `t`에 저장하는 값:

- `observation_t`
- `action_t`
- `reward_t`
- `terminated_t`
- `truncated_t`
- LeRobot 표준 `timestamp_t = frame_index / 30`
- action이 적용된 monotonic `telephone.control_timestamp_ns`

Loop는 반드시 다음 순서를 따른다.

```text
observation_t 확보
action_t 결정
env.step(action_t) -> observation_t+1, reward_t, done_t
observation_t와 action_t/reward_t/done_t를 한 frame으로 기록
```

Image, state, action을 각기 다른 thread timestamp로 섞지 않는다. camera render가 느리면 frame drop 정책과 timestamp를 명시하고 조용히 최근 image를 재사용하지 않는다.

LeRobot 0.4.4의 `add_frame()` validator는 explicit standard `timestamp`를 extra feature로 거부하므로 private episode buffer를 수정하지 않는다. Dataset은 `fps=30`으로 생성하고 표준 timestamp는 LeRobot이 `frame_index / 30`으로 생성하게 한다. 실제 loop timing은 자동 auxiliary column `telephone.control_timestamp_ns`에 int64 shape `(1,)`로 보존한다. 사용자는 이 field를 observation catalog에서 별도로 선택하지 않는다.

LeRobot 0.4.4 metadata에서는 shape `(1,)` scalar feature로 선언되지만 dataset sample을 읽으면
Hugging Face `Value`에 의해 scalar tensor shape `()`로 반환된다. 따라서
`telephone.control_timestamp_ns`, `telephone.segment_index`, `next.reward`, `next.done`과
`telephone.success`는 loader에서 `.item()`으로 읽는다. 이 동작은 integration test로 고정한다.

### 14.3 active-time episode

Record mode 상태는 다음과 같다.

```text
READY -> ARMED -> CAPTURING <-> PAUSED -> REVIEW -> READY/COMPLETE
                                    REVIEW -> RETRY -> ARMED
```

- `Hold to control`이 유효하거나 gripper target이 실제로 움직이는 frame만 physics를 진행한다.
- Clutch가 풀리면 `env.step()`, LeRobot `add_frame()`, frame index와 표준 timestamp를 모두 멈춘다.
- Human viewer `sync()`는 계속 실행하므로 camera orbit/pan/zoom은 사용할 수 있다.
- Pause 중 qpos/qvel/external-force fingerprint가 바뀌면 숨은 transition을 이어 붙이지 않고 현재
  episode를 `FAILED` 처리한다.
- `telephone.segment_index`는 clutch 또는 gripper로 시작된 contiguous active-time 구간마다 증가한다.
- Gripper command는 `0=open`, `1=closed`만 허용한다. 한 번 시작한 operation은 Hold 해제 후에도
  arm action을 zero로 유지하며 target 도달, contact stall 또는 2초 timeout까지 기록한다.
- Tracking loss, timeout, background와 emergency stop에서는 진행 중인 gripper operation도 취소하고
  physics와 haptic을 함께 멈춘다.
- Reset 직후 0.1초 physics settling은 dataset에 넣지 않고, settled observation을 첫
  `observation_t`로 사용한다.
- 성공은 표시만 하며 자동 finish/save하지 않는다. 사용자가 Finish 후 Review에서 Save 또는
  Retry를 선택한다.

### 14.4 metadata

필수 episode/dataset metadata:

- telephone version과 git revision(가능한 경우)
- environment ID와 environment version
- robot type
- task name과 variation
- seed
- initial robot qpos
- initial object pose
- control frequency
- action schema, bounds, unit, frame
- state schema, unit, frame
- selected camera names, shape, position/quaternion, rotation matrix, FOV와 intrinsics/extrinsics
- phone protocol version
- transport
- adapter mapping/scales
- app version(제공되는 경우)
- termination reason

카메라 metadata는 XML의 이름만 복사하지 않고 active MuJoCo model에서 world position, rotation,
vertical FOV와 pixel intrinsics를 episode 시작 시 읽는다. 따라서 사용자가 setup에서 camera
위치를 바꾸면 각 새 episode metadata에 확정 pose snapshot이 함께 저장된다.

### 14.5 episode UX

Native app과 Galaxy WebXR 검증 client는 다음을 제공한다.

- episode 시작/완료/재시도/폐기
- 목표 episode 수와 현재 진행률
- 성공 여부 표시와 필요 시 사용자 override
- 저장 전 schema validation
- 중단 시 현재 episode abort, 완료 episode 보존
- disk space 부족과 writer failure의 명확한 복구 안내
- session 종료는 저장 완료 episode를 finalize하고 저장하지 않은 현재 episode는 abort
- app은 finalize 성공 응답 전 dataset 저장 완료를 표시하지 않음

Writer는 매 30 frame과 save 전에 128 MiB reserve를 재확인한다. Episode commit 전 pending journal을
fsync하고 LeRobot commit 후 Telephone metadata 쓰기가 실패하면 동일한 Save 명령으로 metadata commit만
재시도한다. 프로세스가 그 사이 중단된 dataset은 `telephone dev recover DATASET_PATH`로 journal과
LeRobot `total_episodes`를 대조해 복구한다.

Record runner가 전체 camera/state/write 경로를 30 Hz보다 느리게 5 frame 연속 수행하면 시간축이
왜곡된 dataset을 계속 만들지 않고 현재 episode를 FAILED 처리한다. GPU 가속 또는 scene render cost를
수정한 뒤 Retry한다.

### 14.6 LeRobot 버전

첫 구현 기준은 Python 3.10을 지원하는 0.4 계열의 최신 patch release인 `lerobot==0.4.4`이다. 현재 개발 환경에서 `LeRobotDataset` import까지 확인했다. 이후 writer는 반드시 이 설치본의 실제 API를 probe한 뒤 구현한다.

현재 runtime compatibility pin:

```text
Python                  3.10.20
LeRobot                 0.4.4
MuJoCo                  3.10.0
Pinocchio               4.0.0
NumPy                   2.2.6
opencv-python           4.12.0.88 (현재 OpenCV/Qt camera GUI)
Pygame                  2.6.1 (비활성 fallback backend)
```

LeRobot 0.4.4는 `opencv-python-headless`를 전이 의존성으로 선언한다. 현재 GUI wheel과 headless wheel은
같은 `cv2` package 파일을 소유하므로 둘을 동시에 설치하는 구성은 release dependency로 확정하지 않았다.
개발 환경은 GUI `opencv-python`을 마지막에 설치해 camera setup을 검증하며, clean install과 `pip check`를
동시에 만족하는 배포 경계는 Phase 9 release hardening에서 해결해야 한다.

Phase 1에서 PyPI `pin==4.0.0`, MuJoCo 3.10.0과 LeRobot 0.4.4를 NumPy 2.2.6에서 함께 실행해 Pinocchio model 생성/FK와 LeRobot image/video round trip을 확인했다. 따라서 Rerun의 NumPy 2 metadata와 충돌하지 않는 단일-process 기준선을 채택한다. Rerun은 LeRobot의 전이 의존성일 뿐 Telephone 코드나 제품 기능에서는 사용하지 않는다. 상세 결정은 `docs/adr/0002-python310-numpy2-baseline.md`에 기록한다.

Phase 2의 기본 simulation controller는 active MuJoCo model에서 직접 구한 Jacobian으로 IK를 계산한다. 이 경로는 scene과 kinematics model을 하나로 유지하고 ROS native library overlay가 있는 shell에서도 Pinocchio를 process에 섞지 않는다. Pinocchio integration은 `telephone.control`의 lazy optional boundary로 남기며, ROS `LD_LIBRARY_PATH`가 활성화된 process에서는 native ABI 충돌을 피하기 위해 명확한 오류로 거부한다. 상세 결정은 `docs/adr/0003-mujoco-runtime-kinematics.md`에 기록한다.

현재 Torch/TorchVision은 user site-package에서 제공되므로 Phase 1의 clean environment dependency로 다시 고정한다. LeRobot 0.4.4 video backend는 현재 조합에서 round trip이 검증된 `pyav`를 명시하며, 자동 선택되는 TorchCodec은 clean compatibility test를 통과하기 전까지 사용하지 않는다.

구현 gate:

1. `lerobot==0.4.4` 설치와 compatibility pin 재현
2. 실제 dataset creation/save/load API를 작은 probe로 확인
3. `pyproject.toml` 표준 dependency에 호환 범위를 고정
4. integration test에서 episode 작성 후 다시 읽어 schema와 frame 수 검증
5. 지원 범위를 바꿀 때 compatibility test 수행

## 15. Replay

Replay는 dataset action을 같은 environment action contract로 다시 적용한다.

```bash
telephone dev replay DATASET --episode 0
```

규칙:

- metadata에서 environment/action schema compatibility 확인
- seed와 initial state로 reset
- 원래 control frequency 재현 또는 명시적 speed factor 사용
- replay action shape/dtype/finite 검사
- original trajectory와 replay state 오차 metric 제공
- exact determinism을 보장하지 못하는 원인을 문서화
- schema가 다른 dataset을 암묵적으로 변환하지 않음

## 16. 외부 policy 연결

Telephone은 학습 framework, checkpoint loader, preprocessing pipeline, recurrent state, action chunk queue, inference runner 또는 evaluation suite를 제공하지 않는다. 사용자가 선택한 모델 구조와 학습 방식은 Telephone이 알 수 없으므로 이 부분은 사용자 프로젝트의 책임이다.

Telephone이 보장하는 최소 연결점은 두 가지다.

1. recording에 사용한 것과 동일한 observation catalog/schema
2. environment가 받는 고정된 7D action schema

문서와 실행 가능한 예제는 다음 정도만 제공한다.

```python
from telephone.environment import make

env = make(
    environment="LiftCube-v0",
    robot="Franka-v0",
    observations=["state", "front"],
    render_mode="human",
)

observation, info = env.reset()

try:
    while True:
        # preprocessing, device 이동, action chunking과
        # denormalization은 사용자 policy 코드의 책임이다.
        action = my_policy(observation)

        observation, reward, terminated, truncated, info = env.step(action)
        if terminated or truncated:
            observation, info = env.reset()
finally:
    env.close()
```

Telephone environment boundary는 action shape `(7,)`, `float32` 변환 가능 여부, finite 값과 bounds를 검증한다. 그 밖의 model 관련 동작은 하지 않는다.

Policy 연결 문서에는 다음 표만 명확히 유지한다.

- observation ID에서 실제 key/shape/dtype/unit/frame으로의 mapping
- 7D action의 index/shape/dtype/unit/frame/bounds
- reset과 episode 종료 의미
- dataset frame `t`와 `env.step(action_t)` 정렬 의미
- 최소 callable 예제

Telephone release는 특정 PyTorch, JAX, TensorFlow 또는 diffusion policy API와의 호환성을 약속하지 않는다.

## 17. CLI

일반 사용자 command는 세 개로 제한한다.

```bash
telephone
telephone dashboard
telephone doctor [--json]
```

역할:

- `telephone`: coordinator, pairing, dashboard를 시작하고 app session을 기다림
- `telephone dashboard`: localhost 관리 페이지를 열거나 설정 전용 process 시작
- `telephone doctor`: 문제가 있을 때 read-only 진단

Replay, protocol inspection, catalog dump와 raw transport 실행은 `telephone dev ...` 또는 Python developer API로 분리하고 일반 onboarding에 표시하지 않는다. `teleop`, `record`, environment, robot, observations를 CLI argument로 받는 public command를 만들지 않는다.

## 18. Configuration

우선순위:

```text
내장 safe default
    < dashboard에 저장된 PC 설정
    < app의 validated per-session 설정
```

원칙:

- dataclass 또는 검증 가능한 typed model 사용
- unknown key는 warning 없이 무시하지 않고 오류 처리
- unit을 field name에 포함 (`timeout_s`, `position_m`)
- config version 포함
- effective config 출력 지원
- secret은 일반 config 파일에 평문 저장하지 않음
- credential은 OS keyring 또는 접근 권한이 제한된 별도 secret store에 저장
- robot/task/transport config를 분리하되 한 번의 validation 단계로 합성
- app session 설정이 controller gain, filesystem path, credential 같은 PC admin setting을 덮어쓰지 못함
- dashboard 변경은 typed schema validation 통과 후 atomic하게 저장

Environment variable, config file, CLI override는 automated test와 developer/debug 용도로만 지원한다. 일반 사용자는 JSON/YAML을 직접 편집하지 않는다.

## 19. Logging, metrics, supportability

Logging level:

- 기본 console: 중요한 lifecycle과 사용자 조치만
- `--verbose`: connection, validation, timing detail
- `--debug`: 개발자용 traceback과 protocol counters

기본 metric:

- receive packet rate
- valid/invalid/stale packet count
- latest packet age
- control-loop rate와 overrun
- tracking/clutch/safety state
- action clipping count
- environment step latency
- image render latency
- writer latency/drop count
- haptic mode와 state transition count
- haptic send rate와 dropped/expired feedback count

Log는 bounded rotation을 사용한다. 매 control step console print를 금지한다. support bundle 생성 기능을 고려하되 token, public IP, dataset image 등 민감 정보를 기본 제외한다.

## 20. 오류 모델

최소 예외 계층:

```text
TelephoneError
├── ConfigurationError
├── DependencyError
├── EnvironmentError
├── ProtocolError
├── TransportError
├── PairingError
├── SafetyError
└── DatasetError
```

Broad `except Exception`은 다음 두 경계에서만 허용한다.

- thread/process top-level에서 오류를 capture해 main thread로 전달할 때
- CLI 최상위에서 알려지지 않은 오류를 cleanup 후 보고할 때

두 경우 모두 원래 exception chaining과 debug traceback을 보존한다.

## 21. 테스트 전략

### 21.1 unit test

빠르고 GUI/network 외부 의존성이 없어야 한다.

Environment/action:

- action shape/dtype/bounds
- action NaN/Inf 거부
- reset/step 반환 계약
- observation spec 일치
- close idempotency
- seed 재현성

Pose/adapter:

- identity quaternion
- normalize와 sign ambiguity (`q`와 `-q`)
- rotation pi 부근 안정성
- frame mapping
- clutch 직후 zero target
- release hold
- re-clutch reference reset
- translation/rotation norm clip

Protocol/UDP:

- valid packet
- malformed JSON/UTF-8
- missing/unknown field
- NaN/Inf
- invalid quaternion
- wrong protocol/session
- stale/duplicate sequence
- session reset
- timeout with fake clock
- emergency stop latch
- high-rate latest-only behavior

Coordinator/session configuration:

- pairing 후 runtime catalog 전송
- compatible environment/robot pair만 허용
- required/default observation 처리
- record mode 필수 field 검증
- app이 admin setting을 override하려는 요청 거부
- invalid request가 coordinator process를 종료하지 않음
- session finish 후 새 session 시작 가능
- 동시에 active session 하나만 허용
- dashboard localhost-only bind와 atomic setting persistence
- diagnostics와 catalog에서 credential/path redaction

Contact/Haptic:

- arm/hand/finger의 외부 contact와 MuJoCo self-contact를 collision으로 분류
- 확정된 bilateral grasp contact만 일반 collision에서 제외
- inactive/threshold 미만 contact 무시
- 양쪽 finger가 같은 object를 잡을 때만 grasp
- body collision on/off hysteresis와 debounce
- grasp release debounce
- `BODY_COLLISION`이 `GRASP_HOLD`보다 우선
- transition 즉시 publish와 bounded heartbeat
- stale feedback TTL 후 `NONE`

Dataset:

- observation/action schema와 dtype
- RGB/HWC/uint8
- timestamp monotonicity
- transition alignment
- finish/abort/idempotent close
- metadata completeness

External policy contract:

- catalog에서 선택한 observation key/shape/dtype 일치
- valid 7D action으로 environment step 가능
- wrong shape와 NaN/Inf action을 environment boundary에서 거부
- 최소 policy 연결 예제가 별도 ML dependency 없이 실행 가능

### 21.2 integration test

- MuJoCo model load, deterministic reset, scripted action
- localhost UDP receiver/sender lifecycle
- WebSocket browser message fixture 변환
- coordinator-app catalog/start/finish lifecycle
- dashboard 저장 profile과 app-visible profile ID 연동
- headless RGB render
- local writer round trip
- LeRobot writer round trip
- bidirectional UDP/WebSocket haptic state
- session 종료 시 `NONE` feedback과 worker cleanup
- CLI smoke tests
- all resource cleanup and no leaked non-daemon threads

### 21.3 hardware/manual release test

- supported iOS browser
- supported Android WebXR browser
- native app UDP over typical home/office Wi-Fi
- app background/foreground
- Wi-Fi loss and reconnect
- tracking loss
- emergency stop and explicit clear
- arm/gripper 외부 충돌과 self-collision 동안 지속 진동 시작/유지/종료
- grasp hold 동안 40 ms pulse, 300 ms period 반복
- collision과 grasp 동시 발생 시 collision pattern 우선
- feedback timeout/disconnect 시 진동 자동 중지
- haptic off/on의 phone pose noise와 target jitter 비교
- Cloudflare public WebSocket with pairing
- 30-minute teleop soak test
- multi-episode recording and replay

Manual result는 release checklist에 device/OS/app/runtime version과 함께 기록한다.

## 22. Packaging과 compatibility

현재 확인된 개발 환경 기준선:

```text
Python       3.10.20
MuJoCo       3.10.0
NumPy        2.2.6
Pinocchio    pin 4.0.0
LeRobot      0.4.4
OpenCV       4.12.0.88
```

이 값은 지원 범위 확정이 아니라 최초 구현 probe 기준이다.

Release 전:

- `pyproject.toml`에 실제 검증한 Python/dependency 범위 명시
- 최소/최대 지원 조합 CI
- LeRobot 실제 API probe 후 version constraint 고정
- Linux를 첫 공식 OS로 하고 다른 OS는 테스트한 뒤 지원 표기
- public API와 wire/data schema에 semantic versioning 적용
- protocol major와 package major를 반드시 같게 만들 필요는 없지만 compatibility table 제공

## 23. 구현 단계와 review gate

실행 순서, 단계별 산출물, 상태와 완료 gate의 단일 기준은 [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md)다. 이 가이드는 제품 계약과 전체 Definition of Done을 정의하며 별도의 phase 번호 목록을 중복 유지하지 않는다.

현재 실행 순서는 다음과 같다.

| Phase | 범위 |
|---|---|
| 0 | 계약 고정과 구현 준비 |
| 1 | Python package와 CLI 기반 |
| 2 | MuJoCo environment/robot core |
| 3 | Coordinator와 app session 계약 |
| 4 | 공통 teleop runtime, native UDP 및 Galaxy WebXR test adapter |
| 5 | Contact detection과 haptic feedback |
| 6 | LeRobot recording과 replay |
| 7 | Dashboard와 zero-setup onboarding |
| 8 | iOS browser fallback과 remote transport 제품화 |
| 9 | 외부 policy 최소 연결과 release hardening |

한 번에 한 phase만 구현한다. 각 phase는 실행 가능한 결과와 테스트를 남기고 사용자 review를 받은 뒤 다음 phase로 진행한다. 세부 범위가 바뀌면 먼저 실행 계획을 갱신한다.

## 24. Definition of Done

다음이 모두 충족되어야 첫 상용 앱 대응 release로 본다.

1. 사용자는 PC에서 bare `telephone`만 실행해 coordinator와 pairing을 시작한다.
2. 외부 policy용 최소 환경 factory가 reset/step/render/close 계약을 만족하고 Gymnasium에 의존하지 않는다.
3. environment는 transport, phone, Cloudflare를 import하지 않는다.
4. native app UDP와 browser WebSocket이 같은 snapshot, adapter, runner와 bidirectional session 계약을 사용한다.
5. clutch pose가 누적 delta로 오적용되지 않는다.
6. timeout, tracking loss, app background, e-stop이 안전하게 처리된다.
7. pairing되지 않은 client가 command를 적용할 수 없다.
8. teleop, dataset, 외부 policy 연결 문서가 동일한 action/observation schema를 사용한다.
9. LeRobot dataset을 실제 지원 버전으로 write/read할 수 있다.
10. dataset frame alignment와 metadata가 test로 검증된다.
11. 외부 policy 사용자는 문서화된 observation을 받아 7D action을 반환하는 최소 loop를 실행할 수 있다.
12. Telephone은 특정 ML framework, checkpoint 또는 evaluation 방식을 강제하지 않는다.
13. `telephone`, `telephone dashboard`, `telephone doctor`가 clean install에서 동작한다.
14. viewer, thread, socket, WebSocket server, cloudflared가 정상 종료된다.
15. unit/integration/protocol test가 CI에서 통과한다.
16. 지원 스마트폰/브라우저의 manual release checklist를 통과한다.
17. 신규 사용자가 IP나 config를 직접 편집하지 않고 연결할 수 있다.
18. 일반 사용자는 app에서 environment, robot, mode와 recording observation만 선택하고 control 구성 요소를 조립하지 않는다.
19. arm/gripper 외부 충돌과 self-collision 동안 지속 진동하고, 충돌이 끝나면 즉시 중지한다.
20. 양쪽 finger가 같은 물체를 잡고 있는 동안 짧은 pulse를 반복한다.
21. 충돌과 grasp가 겹치면 몸체 충돌 진동이 우선한다.
22. feedback timeout, disconnect, app background에서 진동이 남지 않는다.
23. App이 runtime catalog에서 compatible environment/robot/observation만 표시한다.
24. App의 유효한 session 요청으로 environment와 recorder가 생성되고 종료 후 coordinator 대기 상태로 돌아간다.
25. Dataset path, credential, controller/safety 설정은 localhost dashboard에만 있고 phone에는 profile ID만 전달된다.
26. `telephone doctor`는 선택적인 read-only 진단이며 정상 onboarding의 필수 단계가 아니다.
27. README의 명령과 공개 API가 실제 release와 일치한다.

## 25. 구현 중 금지 사항

- 기존 데모 구조를 보존하기 위한 불필요한 adapter 추가
- environment 내부 socket/WebSocket/phone 분기
- transport마다 별도 teleop loop 복제
- action/observation schema를 recorder나 예제에서 별도로 재구현
- 매 packet 또는 매 physics step unbounded queue 적재
- 매 physics step vibration을 다시 시작하거나 haptic packet을 무제한 전송
- feedback heartbeat가 끊겼는데 app vibration을 계속 유지
- 매 step console 출력
- import 시 server/viewer/thread 시작
- optional dependency의 top-level import
- LeRobot API 추측 구현
- authentication 없는 public tunnel control
- 정상 packet 수신만으로 e-stop 자동 해제
- 잘못된 shape나 NaN action을 조용히 clip
- 테스트 없이 protocol field 의미 변경
- current working directory에 의존하는 asset 경로
- cleanup을 daemon thread나 process 종료에 맡기기

## 26. Architecture Decision Record가 필요한 변경

다음 변경은 코드만 수정하지 말고 `docs/adr/`에 짧은 결정 기록을 남긴다.

- environment action 의미 또는 frame 변경
- observation field/key/shape 변경
- protocol field나 authentication 변경
- haptic mode, priority, pulse/continuous 의미 변경
- 지원 LeRobot major 변경
- discovery 방식 확정 또는 교체
- dataset timestamp/alignment 의미 변경
- task termination/success 기준의 호환성 깨지는 변경
- public API 제거 또는 이름 변경

ADR에는 문제, 선택지, 결정, 이유, compatibility/migration 영향을 기록한다.

---

Telephone의 성공 기준은 기능 수가 아니다. 처음 사용하는 유료 앱 고객이 빠르게 연결하고, 안전하게 조작하고, 신뢰할 수 있는 데이터를 저장하며, 그 데이터로 만든 policy를 같은 환경에서 재현 가능하게 실행할 수 있어야 한다.
