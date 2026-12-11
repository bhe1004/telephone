# Phase 7 Implementation Plan

> Goal: Android 앱이 나중에 protocol만 구현하면 LAN에서 Teleop과 Record 전체를 사용할 수 있도록 PC
> runtime, native control wire contract, mock app와 conformance gate를 완성한다.

## Non-negotiable behavior

- Native 앱과 WebXR는 wire가 다르지만 `TeleopSnapshot` 이후 동작은 동일하다.
- 기본 `telephone` QR은 native 앱 전용이고 `telephone webxr`만 browser를 연다.
- 하나의 native 앱 안에서 Teleop과 Record를 모두 선택한다.
- Recording, camera, e-stop clear와 finalize는 reliable control command다.
- Android 앱이 없어도 external mock client가 network-only flow를 끝까지 검증한다.
- 각 단계는 구현, 테스트, 자체 review, 수정과 재검증 후 다음 단계로 넘어간다.

## Stages

### 7A Contract freeze — 완료

- App-only QR and pinned WSS ADR
- Native control JSON schemas and valid/invalid fixtures
- App protocol flow and Android checklist
- Contract validator and version rules

Gate: every schema is valid, every valid fixture is accepted, every invalid fixture is rejected, and no WebXR
message is presented as native protocol.

### 7B Secure control server — 완료

- Ephemeral TLS certificate and QR pin
- LAN address selection and WSS lifecycle
- Pair/auth/catalog/start/status request routing
- Single-client, expiry, reconnect and redaction

Gate: actual local WSS integration tests cover pin match/mismatch, one-time secret, invalid credential, second
client, reconnect and bounded shutdown.

### 7C Native Teleop — 완료

- Native session descriptor with routable UDP host
- Mock native client and UDP/HMAC data plane
- E-stop clear, status synchronization and reconnect
- WebXR/native normalized behavior parity

Gate: a network-only mock drives the real LiftCube environment and receives authenticated haptics without any
in-process control-plane shortcut.

### 7D Native Record and cameras — 완료

- Reliable camera and episode commands
- Execution ack ledger and same-sequence retry
- Authoritative camera/recording/finalization status
- LeRobot save/retry/discard/finalize failure paths

Gate: mock native app records, saves, retries, finalizes and reopens a real dataset; duplicate commands never
execute twice.

### 7E Zero-setup onboarding and dashboard — 완료

- Bare `telephone` native QR
- Network/profile settings and migration
- Dataset/Hugging Face/admin setting ownership on PC
- Support status and secret redaction

Gate: a clean profile reaches native pairing with one CLI command and no filesystem path or admin secret is sent
to the app.

### 7F Conformance and report — 완료

- App-facing conformance runner and fixture bundle
- 50 Hz soak, 100 Hz burst, failure matrix and full regression
- Updated native app docs, README, implementation plan and Phase 7 report

Gate: the Android implementation checklist can be completed without reading Python internals.

Review result: frozen 55-fixture manifest, four typed-HMAC vectors, Android result schema/runner, deterministic
30,000-update latest-slot test, actual 100 Hz UDP burst and full 170-test regression passed. The real Android
10-minute soak and Galaxy lifecycle gate remain app-release work because no Android project exists yet.
