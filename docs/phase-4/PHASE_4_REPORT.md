# Phase 4 구현 보고서

> 상태: 완료. 공통 runtime 자동 검증 및 사용자 Galaxy WebXR 기본 동작 확인
>
> 기준일: 2026-07-14

## 구현 결과

Native app이 사용할 low-latency full-duplex UDP data plane을 Phase 3 session lifecycle과 실제 MuJoCo environment에 연결했다.

- Immutable normalized `TeleopSnapshot`
- HMAC-SHA256 인증 `udp_control` / `udp_haptic` wire protocol
- Background UDP receiver와 queue 없는 latest-value container
- Packet size/schema/session/sequence/pose/timestamp validation
- 100 Hz mock phone sender와 인증된 endpoint feedback
- Timeout, tracking loss, app background와 e-stop safety state
- Clutch 기준 cumulative relative phone pose mapping
- 50 Hz monotonic paced `TeleopRunner`
- Coordinator가 소유하는 UDP runtime start/stop/status/clear 경계
- QR token으로 인증되는 `WebXRTeleopSession`
- Galaxy WebXR raw pose의 공통 `TeleopSnapshot` 변환
- WebXR와 native UDP가 공유하는 `PhoneActionAdapter`와 `TeleopRunner`
- Coordinator-owned `LiftCube-v0 + Franka-v0` human viewer QR 실행 경로
- Package WebXR page, Cloudflare tunnel과 terminal QR lifecycle

## Control mapping

클러치를 누르는 edge에서 phone pose와 현재 robot EE pose를 동시에 reference로 저장한다. 이후 target은 각 physics step delta의 합이 아니라 다음 식으로 항상 reference에서 다시 계산한다.

```text
target_position = robot_reference
                + phone_to_robot_rotation
                * (phone_position - phone_reference)
                * translation_scale
```

Rotation도 reference phone orientation의 상대 rotation을 robot base frame으로 옮긴 뒤 robot reference orientation에 적용한다. Adapter가 environment에 주는 action은 Phase 2의 동일한 7D corrective action `[dx, dy, dz, drx, dry, drz, gripper]`다.

재검토에서 Android ARCore/WebXR world frame과 기본 axis mapping 및 rotation composition을 일치시켰다. 구체적인 frame 계약은 ADR 0006에 기록했다. WebXR가 legacy demo가 아닌 공통 runtime adapter여야 한다는 결정은 ADR 0007에 기록했다.

## Failure behavior

- 첫 packet은 `SESSION_STARTED`여야 한다.
- `packet_seq` duplicate/reorder와 감소한 `pose_seq`는 stale로 폐기한다.
- 0.2초 timeout, tracking loss와 app background는 pose reference를 폐기하고 zero corrective action을 낸다.
- 재개 전 실제 clutch release가 필요하다.
- Emergency stop은 transport와 adapter 양쪽에서 latch한다.
- Control-plane clear는 latch만 해제하며 phone의 현재 clutch 값을 조작하지 않는다.
- Session 종료 시 마지막 `NONE` feedback을 learned endpoint로 best-effort 전송하고 socket/thread를 bounded join한다.
- Reconnect는 timeout 뒤 더 큰 phone monotonic timestamp를 가진 인증된 `SESSION_STARTED`만 sequence를 reset한다. 이전 session-start replay는 거부한다.

## Thread와 rendering lifecycle

기본 Teleop observation에는 front camera가 포함된다. Session reset에서 만들어진 MuJoCo EGL context를 runner thread에서 그대로 쓰면 `EGL_BAD_ACCESS`가 발생하므로, environment가 thread ownership을 넘기기 전에 offscreen context를 원래 thread에서 해제한다. Runner 종료 때는 runner thread가 자신이 만든 context를 해제하고 coordinator가 environment를 닫는다.

## Protocol 계약

Phase 4에서 다음 wire schema와 test vector를 추가해 전체 fixture는 26개가 됐다.

- `udp_control.schema.json`
- `udp_haptic.schema.json`
- 각 schema의 valid/invalid fixture
- Cross-language typed preimage/session-derived HMAC의 고정 credential test vector

구체적인 signing 형식과 보안 결과는 ADR 0005에 기록했다.

## 검증 결과

- 100 Hz로 100 packet을 보내도 snapshot slot의 최종 version은 100이고 latest packet만 읽는다.
- Malformed, wrong HMAC, duplicate, old pose와 oversized packet을 분리해 metric으로 집계한다.
- Timeout 뒤 reconnect, sequence reset과 이전 reference 폐기를 검증한다.
- Pairing → catalog → Teleop start → authenticated UDP → clutch motion → MuJoCo EE 이동을 실제 socket으로 검증한다.
- 같은 종단간 경로에서 emergency stop → explicit clear → 실제 clutch release → timeout을 검증한다.
- Camera observation이 활성화된 runner thread에서 EGL context 생성/정리를 검증한다.
- Protocol fixture 26개와 data contract가 통과한다.
- WebXR token authentication, message validation, feedback와 disconnect를 실제 local HTTP/WebSocket으로 검증한다.
- WebXR pose가 Coordinator와 공통 runner를 거쳐 실제 `LiftCube-v0` Franka EE를 움직이는 종단간 test가 통과한다.
- Legacy 전용 테스트 제거 후 전체 test suite는 84개이며 line coverage는 85%다.
- Ruff check와 format check가 통과한다.

## 2026-07-14 재검토 수정

- App session environment가 기본 250 step에서 약 5초 뒤 끝나던 문제를 수정했다. Coordinator-owned teleop session은 success/horizon에 의해 조용히 종료되지 않고 app stop 또는 lifecycle error까지 지속된다.
- Runner worker exception 또는 예상하지 못한 종료를 lifecycle watchdog이 감지해 `SESSION_ERROR`, bounded cleanup과 paired idle 복귀로 처리한다.
- Runner status에 `running`, `exit_reason`, `worker_error_type`을 추가했다.
- Haptic feedback sequence를 transport에서 monotonic하게 강제하고 session 종료 `NONE`도 다음 sequence를 사용한다.
- Android ARCore/WebXR axis mapping과 world-frame rotation composition을 canonical phone frame에 일치시켰다.
- Galaxy QR/WebXR를 `telephone.transports` 아래 공통 session adapter로 다시 구현했다.
- `telephone webxr`가 Coordinator를 통해 `LiftCube-v0 + Franka-v0` human viewer session을 시작한다.
- Root legacy `main.py`, scene/controller, browser HTML과 전용 regression test를 제거했다.
- 실행별 random access token, 단일 browser 제한과 tracking/background/WebSocket disconnect safety를 적용했다.
- Browser feedback은 공통 `HapticState`를 같은 WebSocket으로 반환하며 지원되는 경우 vibration fallback을 사용한다.
- `telephone webxr --no-tunnel` 기동에서 `Environment: LiftCube-v0 + Franka-v0`, local QR/WebXR server와 human viewer lifecycle을 확인하고 `Ctrl+C` 정상 종료를 검증한다.
- Native app 필수 규칙과 conformance gate를 `docs/app/NATIVE_APP_REQUIREMENTS.md`에 고정했다.

## 의도적으로 남긴 경계

- 실제 Android app과 ARCore pose source는 이 repository 범위 밖이며 현재 mock phone이 동일 wire contract를 실행한다.
- Pairing/discovery/QR의 network onboarding은 Phase 7이다. 현재 control plane mock은 in-process이고 motion data plane만 실제 UDP다.
- `telephone webxr`는 실제 app이 없는 동안 내부 test client가 catalog/session을 시작한다. 이는 Phase 7 제품용 network control API를 대체하지 않으며 native app이 복제할 protocol도 아니다.
- Phase 4 시점에는 feedback transport만 제공했다. Phase 5에서 contact 판정, `intensity`, haptic mode 생성과 catalog 광고를 추가한다.
- LeRobot writer와 Record session frame 저장은 Phase 6이다.
- 실제 스마트폰의 지연, 좌표축 감각, clutch ergonomics와 Wi-Fi packet loss는 native app이 연결된 뒤 device checklist로 다시 검토해야 한다.
- Galaxy WebXR는 native UDP와 다른 transport이지만 같은 Coordinator, environment, action adapter와 runner를 사용하는 공식 device-test adapter다. 2026-07-15 사용자가 Galaxy에서 WebXR 기본 동작을 확인했다. 세부 release checklist는 앱 구현 시 다시 수행한다.
