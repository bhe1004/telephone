# Phase 7B Secure Control Server Review

> Review date: 2026-07-16
>
> Result: Passed; Phase 7C may start

## Implemented result

- Runtime별 ECDSA P-256 self-signed TLS identity와 DER SHA-256 QR pin
- `wss://HOST:PORT/v1/control` native control server
- LAN advertised host 자동 선택과 명시적 `config.json` override
- one-time pairing, reconnect authentication, catalog, start session과 authoritative status routing
- credential과 persistent `client_id` 결합 검증
- single-client, browser Origin, URL query와 5초 first-message gate
- secret/credential 비노출 error와 localhost dashboard metrics
- 기본 `telephone`의 `telephone://pair` QR, `telephone webxr` transport 분리
- bounded server shutdown과 임시 private key 삭제

## Review findings and corrections

| 발견 | 수정 | 재검증 |
|---|---|---|
| Python 3.10에 `datetime.UTC` 없음 | `timezone.utc` 사용 | 단위 테스트 32개 통과 |
| 초기 테스트가 start/status wire를 확인하지 않음 | WSS START_SESSION, UDP descriptor와 RUNNING status 검증 추가 | 실제 WSS 통합 테스트 통과 |
| QR secret 성공 후 재사용 경로 미검증 | consumed offer 재전송 거부 테스트 추가 | `PAIRING_REJECTED` 및 socket close 확인 |
| credential만 검사하면 다른 설치 ID가 재사용 가능 | constant-time `client_id` 결합 검증 추가 | 원 client 승인, 다른 client 거부 확인 |
| URL query와 browser-origin 연결 경계 미검증 | HTTP 400/403 차단 및 테스트 추가 | 실제 TLS handshake 테스트 통과 |
| 종료 테스트가 이미 닫힌 client만 사용 | 열린 미인증 WSS를 종료하는 bounded test 추가 | 3초 미만 종료 확인 |

## Security invariants reviewed

- Pairing secret과 credential은 URL, query, dashboard status와 error에 포함되지 않는다.
- QR pin mismatch는 pairing secret을 보내기 전에 TLS 연결을 실패시킨다.
- Pairing/authentication 실패는 generic error만 보내고 해당 socket을 닫는다.
- 한 runtime에는 native control client 하나만 연결된다.
- TLS private key file은 mode `0600`이며 runtime 종료 때 temporary directory와 함께 삭제된다.
- WebXR coordinator는 native WSS server를 열지 않는다.

## Automated evidence

```text
validate_contracts.py
  Validated 55 protocol fixtures and the v1 data contract.

ruff check src tests scripts/phase0/validate_contracts.py
  All checks passed!

test_native_control_server.py + test_coordinator.py
  3 passed

app control + Phase 4 UDP + WebXR + Coordinator + native WSS regression
  10 passed

client binding + native WSS bounded shutdown re-review
  12 passed
```

`compileall`과 `git diff --check`도 통과했다. WebXR recording 회귀에서 기존 dependency warning만 발생했고
실패는 없었다.

## Android handoff added in this stage

- `docs/app/NATIVE_PROTOCOL_FLOW.md`
- `docs/app/ANDROID_NETWORK_SECURITY.md`
- `docs/app/ANDROID_APP_IMPLEMENTATION_CHECKLIST.md`
- `contracts/v1/schemas/native_pairing_*.schema.json`
- `contracts/v1/schemas/native_authentication_*.schema.json`
- `contracts/v1/schemas/native_catalog_*.schema.json`
- `contracts/v1/schemas/native_session_started.schema.json`
- `contracts/v1/schemas/native_app_status.schema.json`

7C에서는 이 보안 control channel을 그대로 사용해 external mock client가 실제 UDP/HMAC Teleop과 haptic을
network-only로 수행하게 한다.
