# Telephone Native App 필수 구현 규칙

> 대상: 향후 유료 Android 및 iOS 앱
>
> 기준 protocol: Telephone Protocol v1
>
> 기준일: 2026-07-16

## 1. 문서의 지위

이 문서는 native app이 Telephone runtime과 안전하고 호환되게 동작하기 위한 필수 규칙이다. `MUST`, `MUST NOT`, `SHOULD`는 제품 요구사항으로 해석한다.

구현 source of truth 우선순위는 다음과 같다.

1. `contracts/v1/schemas`와 valid/invalid fixture
2. ADR 0005의 UDP authentication preimage
3. ADR 0006의 phone pose frame
4. ADR 0009의 app-only QR와 pinned WSS control channel
5. `NATIVE_PROTOCOL_FLOW.md`
6. 이 문서

Runtime 구현과 이 문서가 다르면 앱에서 임의로 우회하지 말고 protocol version과 fixture를 함께 수정해야 한다.

## 2. 현재 runtime 준비 상태

| 항목 | 상태 | Native app 영향 |
|---|---|---|
| App-only QR와 pinned WSS | Phase 7 구현/자동 테스트 완료 | QR endpoint/pin만 사용하고 browser URL로 해석하지 않음 |
| Pair/auth/catalog/session/status | 실제 local WSS 종단간 검증 완료 | public native schema만으로 onboarding/reconnect 구현 가능 |
| Native UDP Teleop/haptic | 실제 network-only LiftCube 검증 완료 | 앱 UDP client를 fixture/HMAC vector 기준으로 구현 가능 |
| Camera/Record/finalize command | 실제 dataset save/retry/discard/reopen 검증 완료 | authoritative status/ack 기준 UI 구현 가능 |
| Zero-setup/profile/dashboard 경계 | clean profile onboarding 검증 완료 | 앱에는 profile ID만 표시하고 PC path/token은 다루지 않음 |
| Conformance bundle/runner | Phase 7F 구현 완료 | 앱 fixture/HMAC/soak 결과를 PC gate로 검사 가능 |
| Galaxy native app/device 검증 | 아직 앱 project 없음 | ARCore/lifecycle/vibration/10분 soak는 앱 구현 후 필수 |
| Galaxy QR/WebXR test adapter | 공통 Coordinator/runner/LiftCube 통합 완료 | Native protocol 대체가 아니라 현재 실제 기기 UX 검증용 |

즉, PC runtime은 Android 앱이 나중에 public protocol만 구현하면 Teleop과 Record 전체를 연결할 수
있는 상태다. Native app은 `inprocess://telephone`을 해석하거나 localhost dashboard를 호출해서는
안 되며 `native_pairing_qr`가 광고한 pinned WSS endpoint만 사용한다. 아직 검증되지 않은 부분은
실제 Galaxy native app의 ARCore, Android lifecycle, vibration과 10분 sender soak다.

`telephone webxr`가 내부 test client로 session을 시작하는 동작은 native app이 복제할 public onboarding contract가 아니다. Native app은 WebXR JSON이나 QR access token을 UDP credential 대신 사용하면 안 되며, `contracts/v1`의 native UDP/HMAC 규약을 따라야 한다.

## 3. 앱이 제공해야 하는 사용자 흐름

앱의 정상 흐름은 반드시 다음 순서를 따른다.

```text
QR scan / runtime discovery
  -> protocol compatibility 확인
  -> one-time pairing
  -> runtime catalog 수신
  -> environment / robot / mode 선택
  -> record mode에서만 observation/task/episodes/dataset profile 선택
  -> START_SESSION
  -> UDP socket 준비
  -> SESSION_STARTED(clutch=false)
  -> tracking 준비
  -> 사용자의 hold-to-control clutch
  -> SESSION_STOPPED 및 모든 haptic 정지
```

앱은 filesystem path, controller gain, workspace limit, contact threshold나 credential 저장 위치를 사용자에게 요구해서는 안 된다. 이런 항목은 PC dashboard 소유다.

## 4. Catalog와 session configuration

- 앱은 runtime catalog에 없는 environment, robot, observation을 만들어 표시하면 안 된다.
- `compatible_pairs`에 포함된 environment/robot 조합만 선택 가능해야 한다.
- Teleop mode에서는 environment, robot과 observation을 선택한다.
- Record mode에서는 여기에 task, episodes, dataset profile/name을 추가한다.
- Required observation은 해제할 수 없다.
- Teleop/Record 모두 runtime catalog의 world camera observation을 0~3대 선택할 수 있다.
- App은 camera pose 수치를 수정하지 않고 PC camera setup 진입 여부와 진행 상태만 다룬다.
- Camera setup 완료 전 AR control과 episode 시작을 활성화하지 않는다.
- `haptics_enabled=true`는 catalog가 haptic mode를 광고할 때만 보낼 수 있다.
- Local dataset path나 Hugging Face token은 app request에 포함하면 안 된다.
- 모든 request/response에서 `protocol_version`과 `session_config_version`을 검사해야 한다.
- 알 수 없는 major protocol은 연결을 거부하고 사용자에게 app/runtime update가 필요하다고 표시한다.

## 5. Native pose 계약

앱은 absolute tracked device pose를 보낸다. Per-frame delta나 robot-frame pose를 계산해서 보내면 안 된다.

- Position unit: meter
- Quaternion order: `[x, y, z, w]`
- Quaternion: finite, normalized, right-handed
- Phone canonical axes: `+x=right`, `+y=up`, `-z=forward`
- Pose origin: 현재 AR tracking session의 stable world origin
- Display rotation이나 portrait/landscape UI rotation은 pose 축에 섞으면 안 된다.

Runtime이 다음 mapping을 소유한다.

```text
phone -z (forward) -> robot +x (forward)
phone +x (right)   -> robot -y (right)
phone +y (up)      -> robot +z (up)
```

Android는 ARCore camera/device pose를, iOS는 ARKit camera transform을 위 canonical frame으로 변환한다. App은 robot workspace clipping이나 translation/rotation scale을 적용하지 않는다.

## 6. Clutch와 reference 규칙

- Control은 반드시 hold-to-control 방식이어야 한다.
- `false -> true` edge에서 runtime이 phone pose와 robot EE pose reference를 잡는다.
- App은 clutch press 직전 또는 press packet에 현재 fresh pose를 포함해야 한다.
- Clutch를 누르지 않은 이동은 robot target에 누적하면 안 된다.
- Release는 pointer/touch up뿐 아니라 cancel, gesture interruption, 화면 잠금, 전화 수신, app background와 tracking loss에서도 발생해야 한다.
- Timeout, tracking loss, reconnect 또는 e-stop 뒤에는 사용자가 실제로 clutch를 놓은 packet이 먼저 전달돼야 한다.
- App이 자동으로 clutch를 다시 켜면 안 된다.
- Re-clutch 시 이전 reference를 재사용하면 안 된다.

## 7. Record episode lifecycle

Record mode에서는 pose data plane과 별도로 다음 episode lifecycle UI를 제공해야 한다.

```text
Start Episode -> Hold/Gripper control -> Finish Episode -> Save 또는 Retry
```

- `START_EPISODE`, `FINISH_EPISODE`, `SAVE_EPISODE`, `RETRY_EPISODE`,
  `DISCARD_EPISODE`는 lossless ordered control channel로 보내야 한다.
- Episode command를 latest-value pose packet이나 유실 가능한 UDP datagram 하나에만 실으면 안 된다.
- Runtime이 반환하는 `READY`, `ARMED`, `CAPTURING`, `PAUSED`, `REVIEW`, `COMPLETE`, `FAILED`
  상태를 기준으로 버튼을 활성화해야 한다.
- `REVIEW`에서만 Save/Retry를 허용하고, 성공 감지만으로 자동 Save하면 안 된다.
- Hold를 놓은 동안 앱은 pose 전송을 계속할 수 있지만 runtime은 simulation physics와 dataset
  frame/timestamp를 함께 정지한다.
- Gripper command는 `0=open`, `1=closed`만 보낸다. Operation이 시작되면 Hold를 놓아도 runtime이
  팔을 고정한 채 target 도달/contact stall까지 gripper frame을 기록한다.
- Emergency stop, timeout, tracking loss와 disconnect에서는 진행 중인 gripper operation도 즉시
  취소한다.
- Retry는 저장되지 않은 현재 episode만 폐기하며 이미 완료된 episode를 삭제하면 안 된다.
- `FAILED` 또는 writer 오류를 숨기지 말고 현재 episode가 보존되지 않았음을 명확히 표시해야 한다.
- 정식 control channel은 persistent command client ID, increasing sequence, execution ack와
  same-sequence retry를 제공해야 하며 ack 전에는 같은 버튼을 다시 실행하면 안 된다.
- Session 종료는 이미 Save된 episode의 dataset finalize이며 현재 미저장 episode를 자동 Save하지 않는다.
- App은 종료 요청을 보낸 즉시 저장 완료로 표시하지 말고 runtime의 finalize 성공 응답을 기다려야 한다.
- Finalize 실패 시 dataset 저장 성공을 표시하면 안 되며 PC runtime 오류와 복구 안내를 노출해야 한다.

Native app용 command acknowledgement wire schema는 `native_control_command.schema.json`과
`native_command_ack.schema.json`이다. 구현 기준과 UI state gate는
`docs/app/ANDROID_CAMERA_AND_RECORDING.md`에 정리되어 있다. WebXR test message를 native protocol로
복제하면 안 된다.

## 8. UDP control datagram

JSON object는 `contracts/v1/schemas/udp_control.schema.json`의 모든 field를 정확히 포함해야 하며 추가 field를 넣으면 안 된다.

권장 전송률:

- 정상 tracking/active session: 50 Hz
- 순간 burst 상한: 100 Hz
- App 내부 outbound queue: 최대 latest packet 1개
- Socket이 밀리면 과거 pose를 보내지 말고 latest pose로 교체

이 전송률은 phone pose data plane의 권장값이며 LeRobot dataset FPS가 아니다. Runtime은 최신
pose를 30 Hz environment action boundary에서 sampling하고 dataset도 정확히 30 Hz로 저장한다.
App은 dataset frame이나 timestamp를 직접 생성하지 않는다.

Sequence 규칙:

- `packet_seq`: 실제 전송 datagram마다 증가
- `pose_seq`: 새 tracked pose를 취득했을 때만 증가
- Gripper/event heartbeat가 같은 pose를 재사용하면 `packet_seq`만 증가
- 첫 datagram은 `SESSION_STARTED`, `clutch=false`
- Timeout 뒤 reconnect도 `SESSION_STARTED`로 시작
- Reconnect에서 `packet_seq`/`pose_seq`는 reset할 수 있지만 `source_timestamp_ns`는 이전보다 커야 함
- Sequence overflow 전에 session을 종료하고 새 session을 시작

Timestamp 규칙:

- Signed 64-bit non-negative nanoseconds
- Wall clock이 아닌 monotonic clock
- Android: `SystemClock.elapsedRealtimeNanos()` 계열
- iOS: continuous/monotonic clock을 nanosecond로 변환
- App process 재시작 후에도 같은 device boot에서 이전 reconnect timestamp보다 커야 함

## 9. UDP authentication

Credential 자체를 UDP payload에 넣으면 안 된다. 모든 control과 haptic packet은 ADR 0005를 정확히 구현해야 한다.

```text
session_key = HMAC-SHA256(
    UTF8(pairing_credential),
    UTF8("telephone-udp-v1:" + session_id)
)
auth_tag = lowercase_hex(HMAC-SHA256(session_key, typed_preimage))
```

Typed preimage 주의사항:

- Integer: 8-byte big-endian unsigned representation, 값은 signed 64-bit 양수 범위
- Float: finite IEEE-754 float64 big-endian
- Boolean: false=`0x00`, true=`0x01`
- String: 4-byte big-endian byte length + UTF-8
- Nullable timestamp: null=`0x00`, value=`0x01` + integer
- `-0.0`은 `+0.0`으로 normalize
- JSON key order, whitespace와 숫자 문자열을 서명하지 않음

App CI는 `udp_control.valid.json`과 `udp_haptic.valid.json`의 고정 test credential로 Python runtime과 같은 tag를 생성해야 한다. Fixture credential은 제품에서 절대 사용하면 안 된다.

## 10. Tracking과 lifecycle event

App은 platform 상태를 숨기거나 `TRACKING`으로 낙관적으로 바꾸면 안 된다.

| 상황 | tracking_state | event | clutch |
|---|---|---|---|
| 정상 새 pose | `TRACKING` | `POSE` | 실제 버튼 상태 |
| Session 시작 | 현재 상태 | `SESSION_STARTED` | `false` |
| 사용자가 누름 | `TRACKING` | `CLUTCH_PRESSED` | `true` |
| 사용자가 놓음 | 현재 상태 | `CLUTCH_RELEASED` | `false` |
| Tracking 상실 | `PAUSED` 또는 platform error | `TRACKING_LOST` | `false` |
| App background | `PAUSED` | `APP_BACKGROUND` | `false` |
| 비상정지 | 현재 상태 | `EMERGENCY_STOP` | `false` 필수 |
| 정상 종료 | `STOPPED` | `SESSION_STOPPED` | `false` |

Android ARCore가 `PAUSED`/`STOPPED`가 되거나 iOS ARKit tracking quality가 usable하지 않으면 즉시 tracking loss로 처리한다. 마지막 valid pose를 새 pose처럼 반복 적용하면 안 된다.

## 11. Emergency stop

- Teleop 화면에 한 번의 동작으로 누를 수 있는 e-stop을 항상 표시해야 한다.
- E-stop event는 UDP로 즉시 보내고 UI에서도 latch한다.
- 정상 pose 수신, reconnect 또는 session 재진입만으로 latch를 해제하면 안 된다.
- 해제는 인증된 control-plane clear 요청과 명시적 사용자 확인을 거쳐야 한다.
- 해제 뒤에도 실제 `clutch=false` packet을 보내기 전에는 control 버튼을 활성화하면 안 된다.
- Control-plane clear가 실패하거나 응답을 잃으면 e-stop 상태를 유지한다.

## 12. Gripper

- `0.0=open`, `1.0=closed`인 normalized target을 보낸다.
- 값은 finite `[0, 1]` 범위다.
- Gripper는 clutch와 독립적으로 갱신할 수 있다.
- 버튼/slider가 취소되거나 app background가 되어도 마지막 의도하지 않은 중간 값을 반복해서 보내지 않는다.

## 13. Haptic feedback

App은 control datagram을 보낸 동일 UDP socket에서 `udp_haptic`을 수신해야 한다.

- HMAC, protocol, session ID를 먼저 검증한다.
- `feedback_seq <= last_feedback_seq`는 stale로 폐기한다.
- `intensity`는 finite normalized `[0, 1]` 값이며 `NONE=0`, active mode는 `(0, 1]`만 허용한다.
- `ttl_ms` 안에 더 최신 packet이 없으면 모든 진동을 중지한다.
- `NONE`: 모든 effect 즉시 중지
- `BODY_COLLISION`: mode가 유지되는 동안 continuous effect
- `GRASP_HOLD`: 짧은 pulse를 약 300 ms 주기로 반복
- 우선순위: `BODY_COLLISION > GRASP_HOLD > NONE`
- Packet마다 vibration API를 재시작하지 않고 mode transition에서 effect lifecycle을 바꾼다.
- Android는 `Vibrator.hasAmplitudeControl()`이 true일 때만 intensity를 amplitude로 적용하고, 그렇지 않으면 timing pattern으로 fallback한다.
- iOS는 normalized intensity를 Core Haptics capability에 맞게 mapping하되 동일 TTL과 stop 규칙을 유지한다.
- Disconnect, session stop, tracking loss와 app background에서 즉시 `NONE`과 같은 local cleanup을 수행한다.
- Haptic이 동작하지 않아도 robot control packet 송신을 막으면 안 된다.

## 14. Platform lifecycle

### Android

- ARCore 지원 여부와 Google Play Services for AR 상태를 session 전에 확인한다.
- Camera permission 거부를 명확한 state로 표시한다.
- Active teleop 동안 화면이 잠들지 않게 하되 app background control은 금지한다.
- Foreground service를 사용한다면 active session에만 한정하고 notification에서 즉시 stop할 수 있어야 한다.
- `onPause`, `onStop`, focus loss에서 clutch release/background event와 haptic stop을 수행한다.

### iOS

- ARKit world tracking 지원 여부와 camera permission을 먼저 확인한다.
- App resign active/background 진입 시 즉시 clutch release, session pause와 haptic stop을 수행한다.
- Background execution으로 teleoperation을 계속하면 안 된다.
- Core Haptics unavailable device에는 단순 vibration fallback을 사용하되 TTL/stop 규칙은 동일하다.

## 15. Credential과 개인정보

- Pairing secret은 1회만 사용하고 persistent storage에 저장하지 않는다.
- Session credential은 OS secure storage 또는 process memory에만 저장한다.
- Credential, secret, raw HMAC key를 log, analytics, crash report나 screenshot에 남기면 안 된다.
- Session 종료/expiry에서 credential-derived key와 endpoint state를 폐기한다.
- Release build에 insecure/no-auth mode를 포함하면 안 된다.
- App analytics에는 raw pose stream을 기본 수집하면 안 된다.

## 16. 오류 표시

다음 상태는 서로 구분해 사용자에게 보여야 한다.

- Runtime을 찾지 못함
- Protocol version 불일치
- Pairing offer 만료
- Credential 만료
- Environment/robot compatibility 오류
- UDP packet timeout
- Tracking unavailable
- Camera permission 필요
- ARCore/ARKit 미지원
- E-stop latched
- Runtime worker/session 종료

오류가 발생해도 자동으로 새 robot command를 만들거나 이전 session credential로 재시도하면 안 된다.

## 17. App conformance test gate

실제 유료 앱 release 전 다음을 자동 또는 device test로 모두 통과해야 한다.

- 모든 protocol valid fixture accept / invalid fixture reject
- Python과 동일한 control/haptic HMAC test vector
- JSON의 `1e-7`과 `0.0000001`, `-0.0` 표현에서 같은 typed HMAC 생성
- 50 Hz 10분, 100 Hz burst에서 outbound queue 증가 없음
- Duplicate/reorder/old session packet 처리
- 200 ms runtime timeout보다 늦게 packet이 끊겼을 때 robot motion 정지
- Tracking loss/background/screen lock/touch cancel에서 clutch false
- Reconnect 전 SESSION_STARTED와 새 timestamp
- E-stop clear 뒤 실제 clutch release 강제
- Haptic stale sequence와 TTL expiry에서 vibration stop
- Android/iOS 좌표 방향 checklist
- Session stop 후 socket, AR session, haptic engine과 credential cleanup
- App/runtime protocol compatibility matrix 기록

이 gate를 통과하지 않은 build는 runtime과 연결되더라도 상용 지원 대상으로 표시하면 안 된다.

실행 가능한 fixture/HMAC/soak 결과 형식과 failure/device matrix는
`docs/app/ANDROID_CONFORMANCE.md`를 따른다.

```bash
python scripts/phase7/run_android_conformance.py
python scripts/phase7/run_android_conformance.py \
  --result PATH/TO/android-conformance-result.json
```

첫 명령은 PC에 고정된 bundle을 검사하고, 두 번째 명령의 `Android result=PASSED`가 앱 자동 gate다.
실제 Galaxy device checklist는 별도로 완료해야 한다.
