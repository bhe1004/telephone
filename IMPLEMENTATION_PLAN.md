# Telephone 구현 계획

> 상태: Phase 6.5 configurable camera setup 구현 완료, PC/Galaxy manual review 대기
>
> 기준 문서: `IMPLEMENTATION_GUIDE.md`
>
> 대상: 오픈소스 PC runtime + 유료 smartphone app과 연결되는 상용 수준 teleoperation/data collection framework

## 1. 이 문서의 역할

`IMPLEMENTATION_GUIDE.md`는 제품 요구사항, 공개 API, protocol, action/observation 의미와 안전 규칙을 정의한다. 이 문서는 그 요구사항을 실제로 구현할 순서, 단계별 산출물, 검증 조건과 review checkpoint로 바꾼 실행 계획이다.

두 문서가 충돌하면 `IMPLEMENTATION_GUIDE.md`의 제품 계약을 우선하고, 구현 순서나 상태가 바뀌면 이 문서를 갱신한다.

## 2. 현재 기준선

현재 저장소의 코드는 기초 데모이며 새 구조를 위해 전면 교체할 수 있다. 다만 다음 자산은 새 구조에 맞는지 검토한 뒤 선택적으로 재사용한다.

- Franka/MuJoCo XML과 mesh asset
- 검증된 controller 및 kinematics 계산
- iOS sensor page와 Android WebXR page의 protocol 참고 자료
- 기존 teleoperation tuning 값

기존 `main.py`, `franka_env`, `teleop_algo`의 module 경계나 실행 구조에는 호환성을 유지하지 않는다. 새 package와 대응 테스트가 완성된 뒤 이 legacy 소스는 제거했다.

개발 환경 기준:

```text
Python                  3.10.20
LeRobot                 0.4.4
MuJoCo                  3.10.0
Pinocchio               4.0.0
NumPy                   2.2.6
opencv-python-headless  4.12.0.88
Pygame                  2.6.1
```

LeRobot dataset API는 설치된 0.4.4를 직접 probe하여 구현하며 추측으로 adapter를 만들지 않는다.

## 3. 구현 원칙

1. 한 번에 한 phase만 진행한다.
2. 각 phase는 독립적으로 실행하거나 검증할 수 있는 결과를 남긴다.
3. phase 종료 시 변경 파일, 실제 검증 명령, 통과 범위와 미검증 범위를 보고한다.
4. 사용자 review 전에는 다음 phase의 대규모 구현을 시작하지 않는다.
5. Root `main.py`는 제거하며 orchestration과 public entrypoint는 package 내부 `telephone` CLI와 coordinator가 담당한다.
6. 일반 사용자의 정상 경로는 긴 CLI argument 없이 `telephone` 한 번으로 시작한다.
7. environment, robot, observations와 record 설정은 app catalog/session protocol로 선택한다.
8. Telephone environment API는 Gym 스타일만 차용하고 Gymnasium API나 registry에 의존하지 않는다.
9. phone motion control contract는 명시적인 승인 없이 touch/joystick 방식으로 바꾸지 않는다.
10. 기존 코드가 새 설계를 방해하면 compatibility layer를 추가하지 않고 교체한다.
11. dataset schema, runtime observation schema와 replay action 정렬을 하나의 계약으로 테스트한다.
12. network timeout, tracking loss, disconnect와 stale haptic packet은 항상 안전 정지로 끝나야 한다.

## 4. 전체 진행표

| Phase | 목표 | 상태 | Review 결과 |
|---|---|---|---|
| 0 | 계약 고정과 구현 준비 | 완료 | Contract 11개 및 LeRobot image/video probe 통과 |
| 1 | Python package와 CLI 기반 | 완료 | 사용자 승인 후 Phase 2 시작 |
| 2 | MuJoCo environment/robot core | 완료 | 사용자 검증 완료, Phase 3 시작 승인 |
| 3 | Coordinator와 app session 계약 | 완료 | 재검토 수정 승인 후 Phase 4 시작 |
| 4 | 공통 teleop runtime, native UDP 및 Galaxy WebXR adapter | 완료 | 자동 통합 검증 및 사용자 Galaxy WebXR 동작 확인 |
| 5 | Contact detection과 haptic feedback | 완료 | 자동 검증 및 사용자 Galaxy 진동 확인 |
| 6 | LeRobot recording과 replay | 검토 대기 | 자체 감사 결함 수정, 113 tests/contract/lint 통과; Galaxy 수동 review 대기 |
| 6.5 | 최대 3대 camera 선택, PC pose setup과 live preview | 검토 대기 | 자동 contract/unit/integration 검증 통과; PC GUI/Galaxy 수동 review 대기 |
| 7 | Dashboard와 zero-setup onboarding | 대기 | - |
| 8 | Browser fallback과 remote transport | 대기 | - |
| 9 | 외부 policy 최소 연결과 release hardening | 대기 | - |

상태는 `대기`, `진행 중`, `검토 대기`, `완료`, `차단` 중 하나만 사용한다.

## 5. Phase 0: 계약 고정과 구현 준비

### 목표

코드를 대량으로 만들기 전에 public contract와 dependency 경계를 executable fixture로 고정한다.

### 구현 항목

- 현재 asset, dependency, import path와 실행 흐름 inventory
- 제거/재사용할 기존 파일 목록
- package/module 최종 구조 확정
- environment/robot ID와 compatibility rule 고정
- 7D action, 22D state와 image observation schema fixture
- `RuntimeCatalog`, `START_SESSION`, command, haptic message fixture
- LeRobot 0.4.4 dataset create/add/save/load API probe
- NumPy/Pinocchio/Rerun dependency 충돌 처리 방안 ADR
- native app이 아직 없어도 protocol을 검증할 mock client 정의

### 완료 조건

- action/observation 예제 payload가 schema validation을 통과한다.
- protocol fixture에 version과 유효/무효 사례가 있다.
- LeRobot probe가 임시 dataset 한 episode를 쓰고 다시 읽는다.
- 새 package 구조와 기존 코드 제거 순서가 문서화된다.
- 다음 phase에서 추측해야 할 핵심 API가 남아 있지 않다.

### Review checkpoint

실제 구현에 사용할 contract, directory tree와 dependency ADR을 먼저 검토한다.

## 6. Phase 1: Python package와 CLI 기반

### 목표

설치 가능한 `telephone` package, 얇은 CLI와 공통 infrastructure를 만든다.

### 구현 항목

- `pyproject.toml`과 `src/telephone/`
- version, typed config, error hierarchy와 structured logging
- package resource loader
- CLI entrypoint
- coordinator/session manager skeleton
- localhost dashboard skeleton
- read-only `telephone doctor` 최소 구현
- unit/integration/protocol test layout

### 완료 조건

```bash
python -m pip install -e .
python -c "import telephone"
telephone --help
telephone doctor
telephone dashboard
telephone
```

- working directory와 무관하게 package resource를 찾는다.
- `telephone`이 coordinator를 시작하고 정상 종료한다.
- import만으로 viewer, network server나 LeRobot writer가 시작되지 않는다.

### Review checkpoint

package 구조, CLI 범위, config 위치와 error 출력 형식을 검토한다.

## 7. Phase 2: MuJoCo environment/robot core

### 목표

transport나 app 없이도 독립 실행 가능한 Telephone environment를 완성한다.

### 구현 항목

- `envs/base/`에 모든 environment가 공유하는 lifecycle, registry, spec, observation/render와 validation 계약 구현
- `envs/task/<task>/`에 concrete environment를 task별 독립 package로 구현
- base가 task를 import하지 않고 task끼리 직접 의존하지 않는 단방향 구조 고정
- 자체 environment/robot registry
- `Franka-v0` robot과 `envs/task/lift_cube/`의 `LiftCube-v0` environment 분리
- robot capability와 environment compatibility 검사
- `make/reset/step/render/close`
- joint PD/controller와 kinematics 경계 정리
- 7D Cartesian action semantics
- 22D state와 `front` RGB observation
- deterministic reset와 seed
- human/rgb_array/headless 실행

### 완료 조건

- `telephone.environment.make(environment="LiftCube-v0", robot="Franka-v0")`가 동작한다.
- reset 결과와 observation spec이 일치한다.
- scripted Cartesian action이 정의된 tolerance 안에서 target을 추종한다.
- invalid action shape, NaN, bounds 위반을 명확히 거부한다.
- environment package가 transport, dashboard나 app protocol을 import하지 않는다.
- `envs/base`가 concrete task module을 import하지 않고 `LiftCube-v0`가 base 계약을 통해 등록된다.

### Review checkpoint

environment API, action 좌표계, rotation 정의와 observation 값 순서를 검토한다.

## 8. Phase 3: Coordinator와 app session 계약

### 목표

app이 runtime catalog를 받고 session을 시작·종료하는 전체 control plane을 만든다.

### 구현 항목

- runtime catalog 생성
- environment/robot compatible pair와 observation catalog 노출
- pairing session, one-time secret와 protocol version
- `START_SESSION` validation
- mode별 설정: Teleop/Record
- single active session lifecycle
- session start/stop/error/status event
- app 없이 검증 가능한 mock client

### 완료 조건

- pairing 후 catalog 조회가 가능하다.
- app 선택값으로 environment/session이 생성된다.
- 잘못된 env/robot/observation 요청은 field-level 오류를 반환한다.
- session 종료 후 다시 paired idle 상태로 돌아간다.
- 동시에 두 session이 실행되지 않는다.

### Review checkpoint

앱에 노출되는 선택 항목이 필요한 최소 자유도만 갖는지 검토한다.

## 9. Phase 4: 공통 teleop runtime과 기기 입력 adapter

### 목표

Android/iOS native app의 주 transport가 될 low-latency full-duplex UDP path를 구현한다. Native app 제작 전에도 같은 Coordinator, environment와 runner를 실제 Galaxy에서 검증할 수 있도록 QR/WebXR test adapter를 함께 제공한다.

### 구현 항목

- background UDP receiver와 latest-value container
- packet version, authentication, sequence와 timestamp validation
- packet loss/reorder/duplicate 처리
- command timeout과 stale tracking 처리
- e-stop 및 명시적 clear 절차
- clutch-relative cumulative pose mapping
- `PhoneActionAdapter`
- paced `TeleopRunner`
- bidirectional feedback channel
- 100 Hz mock phone sender
- package resource 기반 Galaxy WebXR client
- QR access token으로 보호되는 WebSocket transport
- WebXR raw pose를 공통 `TeleopSnapshot`으로 변환하는 adapter
- `telephone webxr`의 Coordinator-owned `LiftCube-v0 + Franka-v0` human viewer session
- Cloudflare Quick Tunnel lifecycle과 terminal QR

### 완료 조건

- 100 Hz 입력에서 queue가 누적되지 않는다.
- phone pose가 per-step delta가 아니라 clutch 기준 상대 target으로 매핑된다.
- timeout, disconnect, malformed packet과 e-stop에서 안전 정지한다.
- reconnect와 새 session이 이전 reference/state를 재사용하지 않는다.
- transport와 environment가 공통 runner를 통해서만 연결된다.
- Native UDP와 Galaxy WebXR가 동일한 `PhoneActionAdapter`, `TeleopRunner`와 `LiftCube-v0`를 사용한다.
- Root legacy scene/controller/browser 소스가 제거되고 QR/WebXR 실행 경로가 package 내부 구현만 사용한다.
- QR token이 없는 page/WebSocket 요청과 두 번째 browser 연결은 거부된다.

### Review checkpoint

latency, coordinate mapping, clutch UX와 failure behavior를 실제 로그로 검토한다.

## 10. Phase 5: Contact detection과 haptic feedback

### 목표

MuJoCo contact를 phone vibration state로 안정적으로 변환한다.

### 구현 항목

- robot body/finger/external object/self-contact geom 분류
- `mj_contactForce` 기반 contact normal force 계산
- arm, hand, finger의 외부 충돌과 robot self-collision detector
- 양쪽 finger의 동일 graspable object 접촉 기반 stable grasp detector
- threshold, debounce와 hysteresis
- `NONE`, `BODY_COLLISION`, `GRASP_HOLD` state machine
- normalized `intensity` (`NONE=0`, active mode `(0, 1]`) protocol field
- physics substep별 contact 수집과 control step peak aggregation
- collision 우선순위
- state transition + heartbeat feedback
- haptic TTL과 app-side stale stop contract
- WebXR duty-cycle/pulse intensity 근사와 native amplitude mapping contract
- runner/dashboard status diagnostic

### 완료 조건

- 팔/그리퍼의 외부 충돌과 self-collision 동안 continuous vibration state가 유지된다.
- stable grasp 동안 40 ms/300 ms 기본 pulse pattern이 유지된다.
- grasp로 확정되기 전 finger contact는 collision이고, 확정된 정상 grasp만 body collision에서 제외된다.
- contact chatter가 haptic mode를 빠르게 토글하지 않는다.
- disconnect/background/TTL 만료 시 vibration이 반드시 중지된다.
- WebXR가 `intensity`를 bounded timing pattern으로 근사하고 native app은 지원 시 amplitude로 적용할 수 있다.

### Review checkpoint

대표 collision/grasp 장면에서 false positive, 진동 패턴과 phone motion jitter 영향을 검토한다.

## 11. Phase 6: LeRobot recording과 replay

### 목표

Teleop session을 선택한 observation으로 LeRobot dataset에 즉시 저장하고 재생한다.

### 구현 항목

- runtime과 분리된 writer interface
- LeRobot 0.4.4 adapter 한정 경계
- canonical action/observation/recording rate를 30 Hz로 통일
- MuJoCo 600 Hz physics와 action당 20 substep으로 정확한 1/30초 environment step 구성
- state/action/image/timestamp 정렬
- clutch가 풀린 동안 physics와 dataset clock을 함께 멈추는 active-time episode state machine
- task, episode, success와 runtime metadata
- episode start/complete/retry/discard
- interruption/abort와 partial file recovery
- disk space와 write failure 처리
- recorded action replay
- dataset schema/runtime schema consistency test

### 완료 조건

- 기본 `state + front` episode를 기록한다.
- 각 저장 frame은 30 Hz action boundary와 일대일 대응하고 LeRobot timestamp는 `frame_index / 30`이다.
- clutch pause 구간에는 physics step, frame index와 dataset timestamp가 모두 증가하지 않는다.
- 저장한 dataset을 `LeRobotDataset`으로 다시 읽는다.
- frame 수, timestamp, action과 observation alignment가 일치한다.
- 완료 episode는 중단 후에도 보존되고 현재 episode만 abort된다.
- replay가 같은 Telephone action contract를 사용한다.
- binary gripper operation은 Hold 해제 후에도 완결되고 unsafe control state에서는 즉시 취소된다.
- WebXR episode command는 persistent client ID, sequence, execution ack와 retry로 중복 실행을 막는다.
- 30 Hz를 지속하지 못하는 renderer에서는 잘못된 dataset을 저장하지 않고 episode를 실패 처리한다.

### Review checkpoint

실제 생성된 dataset directory, metadata, 한 episode 샘플과 replay 결과를 검토한다.

## 12. Phase 6.5: Configurable camera setup과 preview

### 목표

WebXR test client에서 camera를 사용하지 않거나 최대 3대까지 선택하고, teleoperation 전에 PC에서
각 world camera pose를 순서대로 조정한다. 확정된 camera image와 pose metadata를 같은 LeRobot
episode에 저장한다.

### 구현 항목

- `front`, `side`, `top` camera observation catalog와 최대 3대 제한
- Teleop/Record mode 공통 observation 선택
- browser 연결 직후 camera count와 PC 조정 여부 제출
- camera 설정이 끝나기 전 physics, teleoperation과 recorder 시작 차단
- setup window의 fixed overview에 collision-free red camera marker와 방향 표시
- PC keyboard 기반 6-DoF camera pose adjustment
- LeRobot의 `opencv-python-headless` 요구사항과 충돌하지 않는 Pygame preview window
- 한 대씩 확정/이전/취소하는 camera setup lifecycle
- teleoperation 중 selected camera live mosaic
- 선택된 image frame을 preview와 recorder가 공유하고 중복 렌더링하지 않는 latest-frame cache
- episode별 position, quaternion, rotation matrix, FOV와 intrinsics metadata
- WebXR test vibration/상시 diagnostic UI 제거와 connection badge 단순화

### 완료 조건

- camera 0/1/2/3대 조합이 정확한 observation schema를 만든다.
- setup 중 MuJoCo physics time이 증가하지 않는다.
- pose 변경이 한 setup window 안의 marker overview와 active camera image에 반영된다.
- multi-camera image와 pose metadata가 LeRobot round-trip 후 보존된다.
- 카메라 설정 완료 후에만 common `TeleopRunner`가 시작된다.
- 3-camera recording이 30 Hz를 유지하지 못하면 기존 overrun 규칙으로 episode를 실패 처리한다.
- GUI가 없는 환경은 camera adjustment를 실패로 보고하되 기본/headless recording을 손상하지 않는다.

### Review checkpoint

Galaxy WebXR에서 0~3대 선택, PC keyboard adjustment, preview mosaic와 실제 recording을 수동 검토한다.

## 13. Phase 7: Dashboard와 zero-setup onboarding

### 목표

PC 사용자는 `telephone`만 실행하고, 나머지 session 설정은 phone에서 선택하게 한다.

### 구현 항목

- coordinator 시작과 local discovery
- pairing QR 및 연결 상태
- localhost dashboard
- dataset root/profile
- Hugging Face credential 저장 경계
- custom env/robot plugin 관리
- controller/workspace/torque/contact/haptic 설정
- persistent profiles와 schema migration
- full `telephone doctor [--json]`
- support bundle과 민감정보 제거

### 완료 조건

- clean profile에서 bare `telephone` 실행 후 app pairing까지 진행된다.
- phone에는 path/token 대신 profile ID만 전달된다.
- dashboard 설정이 재시작 후 유지된다.
- doctor는 read-only이고 정상 onboarding에 필요하지 않다.
- 잘못된 설정은 session 실행 전에 사용자 친화적으로 차단된다.

### Review checkpoint

첫 사용자 흐름과 문제 해결 흐름을 분리하여 onboarding 단계 수를 검토한다.

## 14. Phase 8: iOS browser fallback과 remote transport 제품화

### 목표

Phase 4 Galaxy WebXR test adapter를 기반으로 iOS browser fallback, network control-plane onboarding과 remote transport를 제품 수준으로 확장한다.

### 구현 항목

- iOS sensor WebSocket adapter
- network control-plane과 연결된 browser pairing/authentication
- WebSocket haptic capability degradation
- native/browser capability negotiation
- iOS/Android browser parity 및 remote transport tests

### 완료 조건

- iOS browser raw sensor가 Phase 4와 같은 `TeleopSnapshot`으로 변환된다.
- browser 제한 기능은 catalog capabilities에 정확히 표시된다.
- remote control channel이 인증 없이 열리지 않는다.
- Phase 7의 network control API를 통해 environment/robot/session을 선택한다.

### Review checkpoint

native app의 주 경로와 browser fallback의 기능 차이를 실제 device별로 검토한다.

## 15. Phase 9: 외부 policy 최소 연결과 release hardening

### 목표

Telephone이 책임질 최소 policy 연결 계약을 문서화하고 첫 공개 release 품질을 확보한다.

### 구현 항목

- 안정된 `telephone.environment.make(...)`
- action/observation schema 자동 문서
- framework 비종속 callable 예제
- policy 입력과 runtime/dataset schema consistency test
- security review와 protocol compatibility table
- CI matrix, wheel/sdist build와 clean-install test
- resource leak/long-run/soak test
- Linux release checklist
- README, examples와 architecture 문서
- 대체 완료된 데모 코드 제거

### 완료 조건

- `examples/07_connect_policy.py`가 ML framework 없이 계약을 설명한다.
- Telephone은 checkpoint loader나 inference framework를 제공하지 않는다.
- README만 보고 설치, pairing, teleop, recording까지 진행할 수 있다.
- automated tests, clean install과 package build가 통과한다.
- protocol/app/runtime compatibility와 지원 OS가 명시된다.
- 장시간 session 후 thread/socket/viewer/resource leak이 없다.

### Review checkpoint

첫 open-source release와 유료 app이 함께 제공할 사용자 경험을 end-to-end로 승인한다.

## 15. 각 phase 종료 보고 형식

앞으로 각 phase 종료 시 다음 형식으로 보고한다.

```text
Phase:
구현 결과:
주요 변경 파일:
검증한 명령과 결과:
직접 확인이 필요한 항목:
남은 위험 또는 결정:
다음 phase 시작 여부:
```

review에서 수정 요청이 나오면 현재 phase 상태를 다시 `진행 중`으로 바꾸고, 완료 조건을 충족한 뒤에만 다음 phase로 이동한다.

## 16. 즉시 다음 작업

Phase 4 native UDP와 Galaxy WebXR test adapter 통합 및 Galaxy 기본 동작 확인을 마쳤다. Phase 5 contact/haptic 경로를 WebXR 기준으로 구현한다.

- Session-derived HMAC-SHA256로 control/feedback datagram을 인증한다.
- Background receiver는 검증된 최신 snapshot 하나만 유지한다.
- Duplicate/reorder, timeout, reconnect, tracking loss와 e-stop을 안전 상태로 처리한다.
- Phone pose를 clutch reference 기준 cumulative robot target으로 변환한다.
- 공통 paced runner가 UDP transport와 MuJoCo environment를 연결한다.
- 100 Hz mock sender와 실제 localhost socket으로 full-duplex 경로를 검증했다.
- Pairing부터 MuJoCo 이동, e-stop clear/release와 timeout까지 종단간 검증했다.
- Continuous app session, worker failure cleanup과 monotonic haptic sequence를 보강했다.
- ARCore/WebXR phone frame과 rotation composition을 ADR 0006으로 고정했다.
- Native Android/iOS app 필수 규칙과 conformance checklist를 문서화했다.
- Galaxy QR/WebXR를 package transport로 구현해 Coordinator, `LiftCube-v0`, 공통 action adapter와 runner에 연결했다.
- Root legacy `main.py`, `franka_env`, `teleop_algo`와 HTML을 제거하고 `telephone webxr`만 QR test entrypoint로 유지한다.
- Per-run QR token, 단일 browser 제한, tracking/background/disconnect cleanup과 haptic return path를 추가했다.

자동 통합 테스트는 WebXR token 인증, browser message normalization, 양방향 feedback, disconnect safety와 WebXR pose에 따른 실제 `LiftCube-v0` Franka EE 이동을 검증한다. Phase 5에서는 physics substep contact force, debounce/hysteresis, normalized intensity, heartbeat/TTL과 WebXR lifecycle stop을 추가한다. Galaxy 진동 판정표는 `docs/phase-5/GALAXY_HAPTIC_SMOKE_TEST.md`에 기록한다.
