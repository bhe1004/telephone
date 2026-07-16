# Galaxy QR/WebXR 공통 runtime 검증

> 목적: Native app 제작 전에 Galaxy Chrome/WebXR를 추가 transport로 사용해 새 Telephone `LiftCube-v0 + Franka-v0` session을 실제 기기에서 검증한다.

> 현재 실기기 결과: 기본 WebXR 동작 `PASS`(사용자 확인, 2026-07-15). 세부 기기/버전 및 release checklist는 앱 통합 시 다시 기록한다.

## 이 실행 경로가 검증하는 것

```text
Galaxy WebXR page
  -> authenticated WebXRTeleopSession
  -> TeleopSnapshot
  -> PhoneActionAdapter
  -> TeleopRunner
  -> LiftCube-v0 + Franka-v0
```

`telephone webxr`는 package 내부 구현만 사용한다. HTML은 `telephone.transports.static` package resource이고 environment는 Coordinator가 생성한다. Root legacy demo source는 제거됐다.

자동 테스트에서 확인하는 항목:

- QR token 없는 page/WebSocket의 접속 거부
- WebXR raw message의 `TeleopSnapshot` 변환
- tracking/background/disconnect 시 clutch 해제
- browser feedback return channel
- Coordinator catalog/session lifecycle
- 공통 runner를 통한 실제 `LiftCube-v0` Franka EE 이동

실제 Galaxy에서 추가 확인할 항목:

- Cloudflare HTTPS QR과 Galaxy Chrome immersive AR
- 손 움직임 방향과 회전 감각
- hold/release, gripper와 emergency-stop UI
- tracking loss와 app background 안전 동작
- 체감 latency와 jitter

이 테스트는 공통 runtime 통합을 검증하지만 native app의 UDP/HMAC packet 구현을 대신하지 않는다. Native UDP는 별도의 authenticated socket test와 app conformance test를 유지한다.

## 사전 확인 명령

Repository root에서:

```bash
cd /home/home/telephone
conda activate telephone
python -m pip install -e ".[dev]"
telephone doctor
cloudflared --version
```

`telephone doctor`가 Python, MuJoCo 또는 Pinocchio 실패를 보고하면 먼저 해결한다. Telephone launcher는 실행 시 ROS Humble overlay가 conda의 Pinocchio를 가리지 않도록 알려진 ROS Python path를 제거한다.

Galaxy에는 최신 Chrome과 Google Play Services for AR가 필요하며 camera permission을 허용해야 한다.

## 실행 명령

```bash
telephone webxr
```

실행되면 다음을 확인한다.

1. MuJoCo 창에 테이블, 파란 cube와 Franka가 보인다.
2. Terminal에 `Environment: LiftCube-v0 + Franka-v0`가 표시된다.
3. Cloudflare HTTPS URL과 terminal QR이 표시된다.

`--no-tunnel`은 PC 측 server 진단에만 사용한다.

```bash
telephone webxr --no-tunnel
```

일반 HTTP는 Galaxy WebXR secure-context가 아니므로 `--no-tunnel` URL로 실기기 AR 성공을 기대하면 안 된다.

## Galaxy 조작 순서

1. Terminal QR을 Galaxy camera로 스캔한다.
2. Chrome에서 `1 · Start AR`을 누르고 camera permission을 허용한다.
3. 중립 자세에서 `2 · Set neutral pose`를 누른다.
4. `3 · Hold to control`을 누르는 동안만 천천히 움직인다.
5. Gripper 버튼으로 cube grasp를 시험한다.
6. 이동을 멈추기 전에 hold 버튼을 놓고 즉시 정지하는지 확인한다.

## 방향 판정

| Phone 이동 | 예상 robot EE 이동 |
|---|---|
| Phone을 앞쪽으로 이동 (`-z`) | Robot base `+x` |
| Phone을 오른쪽으로 이동 (`+x`) | Robot base `-y` |
| Phone을 위로 이동 (`+y`) | Robot base `+z` |

방향이 반대면 gain을 조절하지 말고 즉시 release한 뒤 axis mapping 결함으로 기록한다.

## Safety 판정

- Hold 버튼을 놓거나 손가락이 버튼 밖으로 나가면 즉시 control이 해제돼야 한다.
- Chrome을 background로 보내면 control이 해제되고 neutral pose를 다시 설정해야 한다.
- AR tracking을 잃으면 재설정 전까지 control이 재개되면 안 된다.
- WebSocket disconnect 뒤 이전 clutch reference를 재사용하면 안 된다.
- Emergency stop 후 같은 browser session에서 임의로 해제할 수 없어야 한다.
- QR token이 없는 page URL과 `/ws`는 `403`이어야 한다.
- 두 번째 browser가 같은 session에 연결하면 `409`여야 한다.

## 종료 명령

실행한 Terminal에서:

```text
Ctrl+C
```

Coordinator가 WebXR server, runner, MuJoCo environment와 Cloudflare child process를 순서대로 종료한다. 남은 process 확인:

```bash
pgrep -af 'telephone webxr|cloudflared.*tunnel'
```

아무것도 출력되지 않으면 모두 종료된 것이다.

## 실기기 결과 기록

```text
Date:
Galaxy model:
Android version:
Chrome version:
Google Play Services for AR version:
LiftCube scene opened: PASS/FAIL
Cloudflare URL created: PASS/FAIL
QR opened Telephone page: PASS/FAIL
Start AR: PASS/FAIL
Forward/right/up mapping: PASS/FAIL
Rotation mapping: PASS/FAIL
Gripper: PASS/FAIL
Release/cancel: PASS/FAIL
Background/tracking loss: PASS/FAIL
Emergency stop: PASS/FAIL
Observed latency/jitter:
Notes:
```

### 2026-07-14

```text
Result: NOT RUN
Reason: Galaxy를 현재 사용할 수 없어 실기기 검증 보류
New WebXR -> Coordinator -> LiftCube integration test: PASS
Source checkout PC launch and clean shutdown: PASS
Phone connection and device UX: NOT RUN
```

### 2026-07-15

```text
Result: BASIC PASS
User confirmation: Galaxy WebXR가 정상 동작함
Detailed device/version and safety matrix: 앱 통합 시 재검증
```
