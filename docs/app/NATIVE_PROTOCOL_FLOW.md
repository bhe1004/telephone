# Telephone Native App Protocol Flow

> Android 앱 구현 source of truth 안내서
>
> Protocol: Telephone Protocol v1
>
> Updated: 2026-07-16

## 1. Transport separation

Native 앱은 두 channel을 동시에 사용한다.

| Channel | 역할 | 전달 특성 |
|---|---|---|
| Pinned WSS | pairing, catalog, session, camera, record, ack, finalize | ordered, reliable, bidirectional |
| Authenticated UDP | pose, clutch, gripper, immediate e-stop, haptic | latest-value, low latency, lossy |

WebXR의 URL token, `webxr_control`, `webxr_recording`과 `webxr_camera_config`를 native 앱에서 사용하면
안 된다. 두 client는 `TeleopSnapshot` 이후의 controller/runtime만 공유한다.

Android deep-link와 PC-local settings ownership은 `ANDROID_ONBOARDING_AND_PC_BOUNDARIES.md`에 정의되어
있다.

## 2. Complete app flow

```text
Scan telephone://pair QR
  -> validate native_pairing_qr schema and protocol version
  -> connect to WSS endpoint
  -> verify peer certificate SHA-256 against QR pin
  -> send native_pairing_request
  -> receive native_pairing_accepted credential with matching request_id
  -> send native_catalog_request
  -> receive native_catalog_response with matching request_id and runtime_catalog
  -> user selects environment, robot, Teleop/Record and observations
  -> send start_session
  -> receive native_session_started with UDP host/port
  -> receive native_app_status
  -> configure cameras when status says REQUIRED
  -> start ARCore and UDP socket
  -> first UDP packet is SESSION_STARTED with clutch=false
  -> normal Hold/Gripper/E-stop operation
  -> Record mode uses reliable WSS commands
  -> STOP_SESSION remains pending through dataset finalization
  -> discard credential, socket, AR session and haptic state
```

## 3. QR handling

The custom URI is `telephone://pair`. Decode every required query field into the
`native_pairing_qr` object and validate it before opening a socket.

App rules:

- reject unknown protocol major versions;
- reject expired QR offers before network access;
- require `wss://` and `/v1/control`;
- do not send the secret until certificate pin verification succeeds;
- never log, persist, screenshot or send the QR secret to analytics;
- do not reinterpret the native QR as a WebXR/browser URL.

## 4. WSS authentication

New pairing sends `native_pairing_request`. Reconnect sends
`native_authentication_request`. Credential belongs in the JSON message body only, never the URL.

App storage rules:

- pairing secret: process memory until one successful request;
- credential: Android Keystore-backed storage or process memory;
- persistent `client_id`: random 128-bit-or-greater installation identifier;
- remove credential and derived UDP key on expiry, unpair or session teardown.

After reconnect, wait for the authoritative `native_app_status` before enabling controls.

`native_app_status.teleop` is the source of truth for e-stop, timeout, clutch-release requirement and whether pose
updates are being applied. The app may render local button feedback immediately, but it must reconcile to
`safety_state` and `safety_reason`; local AR state must not clear an `E_STOPPED`, `TIMEOUT` or `PAUSED` runtime state.
One-control-tick diagnostic reasons such as `clutch_reference_captured` are not UI acknowledgement events; use the
persistent `safety_state=CONTROLLING` state to enable active-control UI.

## 5. Session selection

Render only values advertised by `runtime_catalog`.

Teleop selection:

- environment
- robot
- observations, including zero to three world cameras plus required `state`
- haptics enabled only when advertised

Record adds:

- task
- target episodes
- dataset profile ID
- dataset name

The app never sends a filesystem path, Hugging Face credential, controller gain, torque limit or contact threshold.

## 6. Camera preparation

Selected camera IDs must match the observations in START_SESSION. When status is `REQUIRED`, send exactly one
`CONFIGURE_CAMERAS` command containing the same IDs and `adjust_on_pc` choice.

Do not start AR control or an episode until status becomes `COMPLETE` or `NOT_REQUIRED`. `CANCELED` and `ERROR`
return the app to a non-controlling state.

## 7. Reliable command state machine

Use one increasing `command_seq` for every mutating WSS command. Persist the next sequence before sending.

```text
create command
  -> persist exact JSON and next sequence
  -> send
  -> ACCEPTED: keep pending, do not repeat UI action
  -> disconnect/no final ack: reconnect and resend identical command/sequence
  -> EXECUTED: clear pending and apply authoritative status
  -> REJECTED: clear pending, show request correction
  -> FAILED: clear pending, show runtime/recovery error
```

The app must never reuse a sequence with changed command or payload.

## 8. Record mode

```text
READY -> START_EPISODE -> ARMED/CAPTURING/PAUSED
      -> FINISH_EPISODE -> REVIEW
      -> SAVE_EPISODE -> READY or COMPLETE
      -> RETRY_EPISODE -> ARMED (the replacement take starts immediately)
```

`DISCARD_EPISODE` removes only the current unsaved episode. `STOP_SESSION` finalizes already saved episodes and
does not save a REVIEW or active episode automatically. Show success only after final `EXECUTED` ack and
`finalization.state=SUCCEEDED`.

The complete Android camera/recording implementation rules are in
`docs/app/ANDROID_CAMERA_AND_RECORDING.md`.

## 9. UDP startup

Use the host, port and timeout returned in `native_session_started`. Send and receive through one UDP socket.

- first packet: `SESSION_STARTED`, `clutch=false`;
- recommended steady rate: 50 Hz;
- burst ceiling: 100 Hz;
- outbound queue: latest packet only;
- timestamp: `SystemClock.elapsedRealtimeNanos()`;
- all control and haptic HMAC rules: ADR 0005 and contract fixtures.

## 10. Lifecycle cleanup

On tracking loss, `onPause`, `onStop`, focus loss, screen lock or disconnect:

1. set local clutch false;
2. send the matching lifecycle event when a channel remains available;
3. stop all vibration immediately;
4. disable control UI;
5. require an authoritative status and a physical clutch release before re-enabling.

Session stop additionally closes UDP/WSS, ARCore, haptic resources and removes session-derived keys.

## 11. Conformance handoff

앱 구현을 완료한 뒤 `ANDROID_CONFORMANCE.md`에 따라 다음 결과를 생성한다.

- manifest 55개 fixture의 app parser ACCEPT/REJECT 결과
- Kotlin signer의 control/haptic HMAC 4-vector 결과
- 실제 Android sender의 50 Hz 10분 및 100 Hz burst 계측
- 실제 Galaxy lifecycle/좌표/haptic/camera/record checklist

PC에서 `python scripts/phase7/run_android_conformance.py --result ...`가 PASSED여야 한다. 이 자동
결과는 Galaxy device checklist를 대체하지 않는다.
