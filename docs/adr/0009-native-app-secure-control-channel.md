# ADR 0009: Native app LAN control channel과 app-only pairing QR

- Status: Accepted for Phase 7 implementation
- Date: 2026-07-16

## Context

Telephone의 native UDP data plane은 구현되어 있지만 pairing, catalog, session, camera, recording과
finalize는 Python in-process call로만 접근할 수 있다. Android 앱은 UDP pose packet을 보내기 전에
PC runtime을 발견하고, 인증하고, 사용 가능한 기능을 조회하고, session credential과 UDP endpoint를
안전하게 받아야 한다. Record command와 session finalize는 UDP latest-value packet으로 처리할 수 없다.

WebXR QR token과 `webxr_control` message는 실제 기기 검증용 adapter의 protocol이다. Native 앱이 이를
복제하면 native UDP/HMAC 계약과 제품 onboarding 경계가 무너진다.

## Decision

### App-only QR

기본 `telephone` 명령은 `telephone://pair?...` custom URI를 QR로 표시한다. Query를 decode한 object는
`contracts/v1/schemas/native_pairing_qr.schema.json`을 만족해야 한다.

QR에는 다음 값만 포함한다.

- protocol version
- routable LAN WSS endpoint
- one-time pairing session ID와 secret
- offer expiry
- 실행별 TLS certificate의 SHA-256 fingerprint

QR에는 pairing credential, UDP session key, dataset path나 PC 설정을 포함하지 않는다. Native 앱이
설치되지 않은 경우 browser/WebXR로 fallback하지 않는다. `telephone webxr` QR은 별도의 HTTPS URL로
유지한다.

### Pinned WSS control channel

Phase 7 native control은 LAN의 persistent WSS channel을 사용한다. Runtime은 실행마다 self-signed TLS
certificate를 생성하고 QR에 DER certificate SHA-256 fingerprint를 넣는다. 앱은 QR fingerprint와
실제 peer certificate를 constant-time 비교한 뒤에만 pairing secret을 보낸다.

Certificate 검증을 전역으로 끄거나 모든 self-signed certificate를 신뢰하면 안 된다. Certificate와
pairing offer는 runtime 재시작 때 교체한다.

WSS는 다음 reliable control을 소유한다.

- pairing과 reconnect authentication
- runtime catalog
- START_SESSION과 native UDP descriptor
- camera setup
- recording episode command
- emergency-stop clear
- session stop과 dataset finalize
- authoritative status와 execution acknowledgement

Pose, clutch, gripper, immediate e-stop trigger와 haptic feedback은 ADR 0005의 UDP path를 유지한다.

### Authentication lifecycle

첫 WSS message는 `native_pairing_request` 또는 `native_authentication_request`여야 한다. Pairing secret은
한 번 성공하면 폐기한다. Pairing이 반환한 credential은 WSS reconnect authentication과 session-derived
UDP HMAC key에 함께 사용한다.

Credential은 URL, query, log, dashboard status와 error message에 포함하지 않는다. Invalid, expired 또는
다른 client ID의 credential은 연결을 인증하지 않는다. Credential expiry는 active session을 안전하게
종료하고 새 pairing offer를 생성한다.

### Ordered command acknowledgement

Mutating command는 persistent `client_id`, signed 64-bit non-negative `command_seq`, `request_id`와
`session_id`를 포함한다.

- 새 sequence: 한 번만 실행한다.
- 같은 sequence와 같은 canonical command: 현재 또는 최종 ack를 다시 보낸다.
- 같은 sequence와 다른 command/payload: 거부한다.
- 더 작은 sequence: stale로 거부한다.
- reconnect: credential 수명 동안 command ledger를 유지한다.
- stop/finalize: 실제 finalize 성공 또는 실패가 확정되기 전에는 `EXECUTED`를 보내지 않는다.

`ACCEPTED`는 장시간 명령이 접수됐다는 뜻일 뿐 완료가 아니다. 앱은 `EXECUTED`, `REJECTED` 또는
`FAILED`를 받을 때까지 pending UI를 유지한다.

### Authoritative status

서버는 인증 직후와 상태 변경 때 `native_app_status` snapshot을 보낸다. 앱은 로컬 추측이 아니라 이
snapshot으로 Camera, Hold, episode와 finalize UI를 활성화한다. Reconnect 시 가장 최근 status와 pending
command ack를 다시 받아 상태를 복원한다.

## Consequences

- Native app control과 WebXR test protocol은 분리되지만 공통 runtime 이후 동작은 동일하다.
- App은 공인 CA나 인터넷 연결 없이 QR certificate pin으로 로컬 TLS peer를 확인할 수 있다.
- TLS certificate 생성과 보관을 위한 runtime dependency가 추가된다.
- LAN address가 바뀌거나 runtime이 재시작되면 기존 QR은 무효이며 새 QR을 스캔해야 한다.
- Internet/NAT remote control과 browser pose fallback은 Phase 8 범위다.

## Verification

- QR schema/fixture와 URI round trip
- Certificate fingerprint match/mismatch
- One-time secret, expiry와 credential redaction
- First-message authentication gate와 single-client policy
- Command duplicate, stale, sequence/payload conflict와 reconnect replay
- Stop/finalize success 및 failure acknowledgement
- Native UDP와 WebXR normalized behavior parity
