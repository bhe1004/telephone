# Phase 7C Native Teleop Review

> Review date: 2026-07-16
>
> Result: Passed; Phase 7D may start

## Implemented result

- QR 입력 뒤 public pinned WSS/UDP만 사용하는 external native mock client
- Android outbound queue와 같은 50 Hz latest-state UDP pump
- authenticated `udp_haptic` decoder와 stale feedback sequence gate
- change-driven authoritative `native_app_status.teleop` 약 10 Hz push
- safety state/reason, packet age, action count와 end-effector position status
- `CLEAR_EMERGENCY_STOP` reliable command와 reconnect-stable deduplication foundation
- actual LiftCube WSS pair/catalog/start + UDP motion/haptic + WSS reconnect flow
- Native UDP/WebXR normalized snapshot, action과 safety parity test
- Android ARCore/UDP/HMAC/Hold/e-stop/haptic 구현 문서

## Review findings and corrections

| 발견 | 수정 | 재검증 |
|---|---|---|
| 기존 app status에 e-stop/timeout/control 상태가 없음 | required `teleop` authoritative object와 fixture 추가 | 55 contract fixtures 통과 |
| 최초 mock이 status를 기다리며 UDP 전송을 멈춤 | 50 Hz latest-state pump 구현 | 기본 200 ms timeout 없이 실제 runtime 통과 |
| 한 tick짜리 `clutch_reference_captured`를 UI gate로 기다림 | 지속 상태 `CONTROLLING`을 gate로 사용 | status push test 통과 |
| `pose_applied_steps`가 실제 이동 전에도 증가 | end-effector X 위치 변화 자체를 기다림 | 실제 이동 `> 0.005 m` 확인 |
| haptic decoder의 NaN/TTL 경계 부족 | finite intensity와 `[1,1000] ms` 검증 추가 | tamper/malformed unit test 통과 |
| E-stop parity에서 clutch 의미가 선택적 | native e-stop packet의 `clutch=false`를 필수화 | WebXR/native parity 통과 |

## End-to-end behavior proved

External mock은 Coordinator method를 호출하지 않고 다음을 수행했다.

```text
telephone://pair QR
  -> pinned WSS pairing
  -> catalog
  -> START_SESSION
  -> authenticated UDP SESSION_STARTED
  -> READY / 50 Hz pump
  -> Hold + 6DoF trace
  -> real LiftCube end-effector movement
  -> authenticated haptic receive
  -> immediate UDP e-stop
  -> reliable WSS clear ack
  -> APP_BACKGROUND safe pause
  -> WSS credential reconnect + authoritative status
  -> physical Hold release
  -> timeout safe state
```

## Automated evidence

```text
Phase 7C focused protocol/parity/WSS/real-runtime suite
  11 passed

UDP + haptic + adapter + WebXR + native full related regression
  35 passed, 8 existing dependency warnings

validate_contracts.py
  Validated 55 protocol fixtures and the v1 data contract.

ruff / compileall / git diff --check
  passed
```

## Android handoff added in this stage

- `docs/app/ANDROID_TELEOP_IMPLEMENTATION.md`
- expanded `docs/app/NATIVE_PROTOCOL_FLOW.md`
- expanded `docs/app/ANDROID_APP_IMPLEMENTATION_CHECKLIST.md`
- `native_app_status.teleop` schema and fixtures
- `src/telephone/conformance/native_mock_client.py` executable wire reference
- `tests/integration/test_native_network_teleop.py` end-to-end reference
- `tests/unit/test_native_webxr_parity.py` transport parity reference

7D에서는 같은 WSS command ledger를 camera preparation, complete Record episode lifecycle과 dataset
stop/finalize까지 확장한다.
