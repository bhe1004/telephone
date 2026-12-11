# Phase 7 Native App Runtime Completion Report

> Completion date: 2026-07-16
>
> Scope: Android 앱이 나중에 public protocol을 구현하면 LAN에서 Teleop과 Record 전체를 사용할 수
> 있도록 PC runtime과 handoff artifact를 완성
>
> Result: PC runtime scope complete; Android build/device validation pending by design

## 1. User-visible outcome

기본 명령은 native app 전용이다.

```bash
telephone
```

이 명령은 localhost dashboard, app-only `telephone://pair` QR, pinned WSS control plane과 authenticated
UDP data plane을 시작한다. Browser 테스트는 명시적으로 분리되어 있다.

```bash
telephone webxr
telephone webxr --record
```

Native 앱과 WebXR의 wire는 다르지만 normalize 이후 같은 `TeleopSnapshot`, action adapter, safety,
MuJoCo runner, camera setup, recorder와 haptic mapper를 사용한다.

## 2. Completed stages

| Stage | 완료 결과 |
|---|---|
| 7A | app-only QR/WSS/command/status schema, ADR과 Android 요구사항 고정 |
| 7B | 실행별 ECDSA certificate, SHA-256 pin, pair/auth/catalog/start/status WSS server |
| 7C | network-only native client의 실제 UDP Teleop/haptic/e-stop/reconnect와 WebXR parity |
| 7D | camera gate, ordered command completion, episode Save/Retry/Discard와 dataset finalize/reopen |
| 7E | clean-profile onboarding, versioned dataset profiles, localhost settings/CSRF, doctor/redaction |
| 7F | 55-fixture manifest, four HMAC vectors, Android result runner, rate/failure/full regression gate |

각 단계는 구현 후 별도 review에서 문제를 찾고 수정한 뒤 다음 단계로 이동했다. 세부 finding은
`PHASE_7A_REVIEW.md`부터 `PHASE_7F_REVIEW.md`까지 기록되어 있다.

## 3. End-to-end behavior proved

```text
app-only QR
  -> TLS pin 검증
  -> one-time pair / credential reconnect
  -> catalog
  -> Teleop 또는 Record session
  -> camera preparation when selected
  -> 50 Hz authenticated UDP pose + haptic return
  -> reliable camera/e-stop/episode commands
  -> authoritative status
  -> STOP_SESSION
  -> real LeRobot finalize
  -> fresh-process dataset reopen
```

Network-only mock은 Coordinator/runtime Python object를 직접 참조하지 않고 public WSS/UDP만 사용한다.
Record integration은 front camera 영상과 state/action을 기록하고, Retry/Discard/Save, duplicate Save,
finalize와 fresh process reopen까지 검증한다.

## 4. Safety and reliability result

- 첫 packet과 timeout 뒤 reconnect는 fresh `SESSION_STARTED`/timestamp 필요
- HMAC tamper, wrong session, malformed, duplicate, reorder와 replay packet 미적용
- 200 ms packet timeout에서 robot action 정지
- tracking loss/background/e-stop/reconnect 뒤 physical clutch release 필요
- e-stop은 authenticated WSS clear만으로 latch를 풀되 release 전 control 재개 금지
- camera COMPLETE 전 runner와 episode 시작 차단
- reliable command는 persistent client/sequence ledger로 exactly-once effect 제공
- disconnect 중 ACCEPTED command는 reconnect 뒤 final ack/status로 복구
- STOP_SESSION은 실제 writer finalize가 끝난 뒤에만 EXECUTED
- finalize failure는 FAILED ack/status이며 저장 성공으로 표시되지 않음
- app-visible catalog/status에는 PC path, HF token, QR secret, credential와 dashboard CSRF가 없음

## 5. PC configuration boundary

앱은 environment/robot/mode/observations/task/episodes/dataset profile ID/name만 선택한다. 다음 항목은 PC
소유이며 app request로 덮어쓸 수 없다.

- dataset profile ID에서 local path로의 mapping
- advertised LAN host와 bind settings
- Hugging Face credential 값
- controller/workspace/contact/haptic tuning
- dashboard admin/CSRF state

Phase 7 dashboard는 onboarding에 필요한 advertised host와 default dataset root를 typed/atomic config로
저장하고 HF credential presence만 보여 준다. Custom plugin 관리, advanced tuning UI와 support-bundle
packaging은 현재 built-in `LiftCube-v0`/`Franka-v0` 연결에 필요하지 않아 Phase 9 release hardening 범위로
남긴다.

## 6. Verification result

```text
pytest -q
  170 passed, 48 third-party warnings

python scripts/phase0/validate_contracts.py
  55 protocol fixtures and v1 data contract passed

python scripts/phase7/run_android_conformance.py --json
  PASS, bundle v1, protocol v1, 55 fixtures, 4 HMAC vectors

python -m ruff check .
python -m compileall -q src scripts
git diff --check
  passed

telephone doctor --json
  PASS with normal PC permissions; optional Torch/HF warnings only
```

## 7. Android developer document set

읽는 순서:

1. `docs/app/ANDROID_APP_IMPLEMENTATION_CHECKLIST.md`
2. `docs/app/NATIVE_PROTOCOL_FLOW.md`
3. `docs/app/ANDROID_NETWORK_SECURITY.md`
4. `docs/app/ANDROID_ONBOARDING_AND_PC_BOUNDARIES.md`
5. `docs/app/ANDROID_TELEOP_IMPLEMENTATION.md`
6. `docs/app/ANDROID_CAMERA_AND_RECORDING.md`
7. `docs/app/ANDROID_CONFORMANCE.md`
8. `docs/app/NATIVE_APP_REQUIREMENTS.md`

이 문서들과 `contracts/v1`만으로 앱 protocol/state machine/test를 구현할 수 있으며 Python internals를
읽을 필요가 없다.

## 8. Remaining external validation

Android app source와 APK가 아직 없으므로 다음은 완료로 주장하지 않는다.

- Android Studio/Gradle build와 Galaxy 설치
- QR Intent Filter 실제 open
- ARCore 좌표와 orientation device test
- background, screen lock, 전화 수신과 touch cancel safety
- Galaxy vibration amplitude fallback/TTL
- 실제 Android sender 50 Hz 10분 및 100 Hz burst 결과
- Android-generated conformance JSON의 `Android result=PASSED`

앱 개발이 시작되면 `ANDROID_CONFORMANCE.md`의 자동 result gate와 Galaxy device gate를 통과한 뒤
Protocol v1 호환 build로 표시한다.
