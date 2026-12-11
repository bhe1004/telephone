# Android Native Teleop Implementation

> Galaxy/ARCore 앱의 Telephone Teleop 구현 source of truth
>
> Protocol: Telephone Protocol v1
>
> Updated: 2026-07-16

## 1. 앱 내부 구성

권장 책임 분리는 다음과 같다.

| 구성 | 책임 |
|---|---|
| `ArPoseSource` | ARCore tracking state와 최신 world pose 제공 |
| `TeleopStateMachine` | Hold, gripper, e-stop, lifecycle event와 local latch |
| `UdpControlPump` | 최신 state 1개를 50 Hz로 HMAC 서명해 전송 |
| `UdpHapticReceiver` | 같은 UDP socket에서 feedback 인증, sequence와 TTL 적용 |
| `NativeControlClient` | pinned WSS, session/status, e-stop clear와 reliable command |
| `TeleopViewModel` | local input과 authoritative server status를 UI state로 결합 |

ARCore callback thread에서 UDP를 직접 보내지 않는다. Callback은 latest pose를 atomic하게 교체하고,
`UdpControlPump`가 일정한 50 Hz deadline에서 그 순간의 최신 값만 읽는다. 과거 pose queue를 만들지 않는다.

## 2. Session 시작 순서

1. Pinned WSS pairing/authentication을 완료한다.
2. Catalog에서 environment, robot, observation과 haptic 지원 여부를 확인한다.
3. `start_session`을 보내고 `native_session_started`를 받는다.
4. Camera가 선택됐다면 `native_app_status.camera_setup=COMPLETE`까지 기다린다.
5. ARCore tracking을 시작하고 neutral 안내를 표시한다.
6. 응답의 UDP host/port로 하나의 datagram socket을 연다.
7. 첫 packet을 `SESSION_STARTED`, `clutch=false`로 보낸다.
8. `native_app_status.teleop.safety_state=READY`를 받은 뒤 Hold를 활성화한다.

`PREPARING`, `DISCONNECTED`, `PAUSED`, `TIMEOUT`, `E_STOPPED`에서는 robot control이 활성화됐다고 표시하면
안 된다.

## 3. ARCore pose 값

- `position_m`: ARCore world-space camera/device position, meters, `[x, y, z]`
- `orientation_xyzw`: 같은 world frame의 unit quaternion, `[x, y, z, w]`
- quaternion norm 허용 범위: `[0.9, 1.1]`; 전송 전 normalize 권장
- timestamp: `SystemClock.elapsedRealtimeNanos()`와 같은 monotonic nanoseconds

앱은 pose를 robot frame으로 바꾸거나 robot target/action을 계산하지 않는다. PC의 공통
`PhoneActionAdapter`가 WebXR와 동일한 phone-to-robot mapping을 수행한다. Hold를 처음 누른 순간의 phone
pose와 robot end-effector pose가 neutral reference가 된다.

## 4. 50 Hz latest-state pump

정상 주기는 20 ms다. 일시 burst 상한은 100 Hz이며 backlog를 따라잡기 위해 여러 과거 packet을 연속으로
보내면 안 된다.

매 datagram마다 증가:

- `packet_seq`: 실제 send마다 `+1`
- `pose_seq`: 새 tracked AR pose를 latest slot에 넣었을 때만 `+1`

Hold/gripper/event heartbeat가 같은 pose를 재사용하면 `packet_seq`만 증가한다. Sequence는 signed 64-bit
non-negative 범위다.

Pump가 보내는 state는 다음 값을 항상 모두 포함한다.

- current tracking state
- session active
- Hold/clutch
- local e-stop latch
- latest position/quaternion
- normalized gripper `[0, 1]`
- one-shot event 또는 `POSE`

Event packet을 보낸 다음 heartbeat event는 다시 `POSE`로 돌아간다. 단, clutch, e-stop, tracking과 gripper
state 자체는 다음 사용자 변경까지 유지한다.

## 5. Hold와 lifecycle state machine

| 사용자/플랫폼 동작 | `tracking_state` | `event` | `clutch` |
|---|---|---|---|
| session 첫 packet | 현재 상태 | `SESSION_STARTED` | `false` |
| Hold press | `TRACKING` | `CLUTCH_PRESSED` | `true` |
| tracked pose | `TRACKING` | `POSE` | 현재 Hold |
| Hold release | `TRACKING` | `CLUTCH_RELEASED` | `false` |
| gripper 변경 | 현재 상태 | `GRIPPER_CHANGED` | 현재 Hold |
| tracking loss | `PAUSED` 또는 platform error | `TRACKING_LOST` | `false` |
| app background/screen lock | `PAUSED` | `APP_BACKGROUND` | `false` |
| e-stop | 현재 상태 | `EMERGENCY_STOP` | `false` |
| 정상 종료 | `STOPPED` | `SESSION_STOPPED` | `false` |

Timeout, tracking loss, background, reconnect와 e-stop clear 뒤에는 실제 `clutch=false` packet이 server에
도달하기 전까지 재제어를 막는다. 이전 neutral reference를 재사용하지 않는다.

## 6. Emergency stop

E-stop tap은 WSS 왕복을 기다리지 않고 즉시 다음을 수행한다.

1. local e-stop latch를 `true`로 만든다.
2. clutch를 `false`로 만든다.
3. `EMERGENCY_STOP` UDP packet을 즉시 보내고 50 Hz heartbeat에도 latch를 유지한다.
4. vibration을 즉시 중지한다.
5. UI를 `E_STOPPED` pending/confirmed 상태로 만든다.

해제 시 사용자의 명시적 확인 뒤 outbound e-stop bit를 `false`로 준비하고, WSS
`CLEAR_EMERGENCY_STOP` command를 보낸다. `EXECUTED` ack와 authoritative status를 모두 확인한다. 실패나
disconnect에서는 local latch를 유지한다. 해제 성공 뒤에도 Hold release가 먼저 필요하다.

## 7. UDP authentication

Credential 자체를 UDP payload에 넣지 않는다.

```text
session_key = HMAC-SHA256(
  key = UTF8(pairing_credential),
  data = UTF8("telephone-udp-v1:" + session_id)
)
```

Control과 haptic canonical preimage는 [ADR 0005](../adr/0005-authenticated-udp-teleoperation.md)의 byte order를
그대로 구현한다. 정수는 big-endian unsigned 64-bit encoding을 사용하되 허용 값은 signed 64-bit
non-negative 범위다. Float는 IEEE-754 big-endian float64이며 `-0.0`은 `0.0`으로 normalize한다.

Kotlin 구현은 Python fixture의 `auth_tag`와 byte-for-byte 같은 결과를 내야 한다. JSON key 순서나 숫자 출력
형식에 서명하지 말고 ADR의 binary preimage field 순서에 서명한다.

## 8. Haptic receiver

Control을 보낸 동일 UDP socket에서 `udp_haptic`을 수신한다. 진동 전에 다음 순서로 검증한다.

1. UTF-8 JSON object와 exact field set
2. protocol version와 current `session_id`
3. integer, finite intensity, mode와 TTL 범위
4. HMAC tag constant-time comparison
5. `feedback_seq > last_feedback_seq`

TTL은 PC와 phone monotonic clock 값을 서로 빼서 계산하지 않는다. Packet을 phone에서 받은 monotonic 시각을
기준으로 `ttl_ms` 뒤 진동을 중지한다. 새 feedback이 없어도 TTL 만료 callback이 반드시 vibration을 끈다.
`NONE`은 즉시 진동을 중지하고, background/disconnect/e-stop에서도 TTL을 기다리지 않고 중지한다.

## 9. WSS와 UDP reconnect 구분

- WSS만 재연결되고 UDP pump가 계속 정상 전송 중이면 UDP sequence를 reset하지 않는다.
- UDP가 200 ms 기본 timeout을 넘겼다면 새 sender epoch의 첫 packet은 반드시 `SESSION_STARTED`다.
- Timeout reconnect에서는 packet/pose sequence를 reset할 수 있지만 새 `source_timestamp_ns`는 이전 sender의
  마지막 timestamp보다 커야 한다.
- WSS authentication 뒤 첫 `native_app_status`를 받을 때까지 control UI를 잠근다.

Server status는 변경 감지형 약 10 Hz snapshot이다. 한 control tick만 유지되는 diagnostic reason을 command
ack처럼 기다리지 않는다. 지속 UI는 `safety_state`를 기준으로 하고 `safety_reason`은 설명/문제 해결에 쓴다.

## 10. 검증 기준

- 50 Hz pump 동안 timeout이 발생하지 않는다.
- 100 Hz burst에서도 server는 latest pose만 사용하고 stale queue를 실행하지 않는다.
- WebXR와 native 동일 trace가 같은 normalized snapshot, robot action과 safety state를 만든다.
- 실제 runtime에서 phone Z `-0.04 m` trace가 현재 mapping 기준 robot X 양의 방향 이동을 만든다.
- Haptic valid fixture를 인증하고 tag/intensity/session/sequence 변조를 거부한다.
- E-stop clear 후 clutch를 놓지 않은 재제어가 `PAUSED`로 남는다.
- Background 후 reconnect에서 server status와 local state가 일치하기 전까지 Hold가 비활성화된다.

Python 쪽 실행 가능한 reference client는 `src/telephone/conformance/native_mock_client.py`, end-to-end 검증은
`tests/integration/test_native_network_teleop.py`, WebXR parity 검증은
`tests/unit/test_native_webxr_parity.py`다.
