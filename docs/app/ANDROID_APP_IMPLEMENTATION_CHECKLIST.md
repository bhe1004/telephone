# Telephone Android App Implementation Checklist

> 이 문서는 Phase 7 PC runtime이 완성된 뒤 Android 앱을 구현할 때 사용하는 체크리스트다.

보안 연결 세부 구현은 [ANDROID_NETWORK_SECURITY.md](ANDROID_NETWORK_SECURITY.md)를 함께 따른다.
ARCore/UDP/Hold/e-stop/haptic 구현은 [ANDROID_TELEOP_IMPLEMENTATION.md](ANDROID_TELEOP_IMPLEMENTATION.md)를
따른다.
자동 fixture/HMAC/soak 결과와 실제 Galaxy release gate는
[ANDROID_CONFORMANCE.md](ANDROID_CONFORMANCE.md)를 따른다.

## Project modules

- [ ] `protocol`: JSON models, schema fixture tests, version negotiation
- [ ] `pairing`: QR parser, app-only deep link, certificate pinning, credential lifecycle
- [ ] `control`: persistent WSS client, request/response routing, reconnect, command ledger
- [ ] `teleop`: ARCore absolute pose, clutch/gripper/e-stop state machine, UDP sender
- [ ] `haptics`: authenticated UDP receiver, TTL, mode transition, amplitude fallback
- [ ] `recording`: episode UI driven only by authoritative runtime state
- [ ] `lifecycle`: background/tracking/focus loss cleanup
- [ ] `ui`: catalog selection, camera preparation, Teleop/Record parity and errors

## Build and platform

- [ ] Release build contains no insecure/no-auth mode
- [ ] `INTERNET`, camera and vibration permissions are minimal and documented
- [ ] ARCore and Google Play Services for AR capability checked before session start
- [ ] `SystemClock.elapsedRealtimeNanos()` used for UDP source timestamps
- [ ] Screen stays awake only during an active session
- [ ] Background teleoperation is impossible
- [ ] Debug logs redact QR secret, credential, HMAC key and raw pose by default

## QR and pairing

- [ ] `telephone://pair` Intent Filter opens the app
- [ ] Browser fallback is not registered for the native pairing URI
- [ ] QR schema, version, expiry, WSS endpoint and certificate fingerprint validated
- [ ] Certificate pin checked before sending the one-time secret
- [ ] Pairing secret erased after one successful request
- [ ] Credential stored only in Keystore-backed storage or process memory
- [ ] Reconnect uses `native_authentication_request`, not the QR secret
- [ ] Hold/e-stop UI reconciles to `native_app_status.teleop`, never local state alone

## Feature parity

- [ ] Teleop and Record are selectable inside the same app after one pairing
- [ ] Neutral pose, Hold, 6DoF motion and Gripper match WebXR semantics
- [ ] Emergency stop is always reachable and locally latched
- [ ] Zero to three world cameras selectable from catalog only
- [ ] PC camera setup completion gates AR and episode controls
- [ ] Start/Finish/Save/Retry/Discard episode lifecycle implemented
- [ ] End Session waits for dataset finalize success/failure
- [ ] Collision and grasp haptic modes implement TTL stop

Camera/Record 구현 전에는 `ANDROID_CAMERA_AND_RECORDING.md`의 state table, durable pending-command 규칙과
finalization gate를 먼저 적용한다.

QR/deep-link, profile ID와 PC admin 경계는 `ANDROID_ONBOARDING_AND_PC_BOUNDARIES.md`를 따른다. Android
코드에 PC filesystem path, dashboard API 또는 Hugging Face token 입력 화면을 추가하지 않는다.

## Conformance tests

- [ ] `android_conformance_manifest.json`의 55개 fixture 결과가 모두 기록됨
- [ ] Every `contracts/v1` valid fixture accepted
- [ ] Every `contracts/v1` invalid fixture rejected
- [ ] Python/Kotlin UDP control and haptic HMAC 4-vector outputs match
- [ ] WSS command same-sequence retry sends byte-equivalent semantic payload
- [ ] Duplicate/stale/conflicting command ack behavior verified
- [ ] 50 Hz 10-minute test has no growing outbound queue
- [ ] 100 Hz burst converges to latest pose
- [ ] Tracking loss/background/screen lock always releases clutch
- [ ] Reconnect starts UDP with a fresh `SESSION_STARTED`
- [ ] Haptic stale sequence and TTL expiry stop vibration
- [ ] Stop/finalize failure never displays dataset success
- [ ] PC runner reports `Android result=PASSED`
- [ ] Galaxy device model, Android/ARCore version, app/runtime commits are recorded
