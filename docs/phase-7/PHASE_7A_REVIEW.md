# Phase 7A Contract Freeze Review

> Review date: 2026-07-16
>
> Result: Passed; Phase 7B was allowed to start

## Implemented result

- Native app-only `telephone://pair` QR와 pinned `wss://.../v1/control` 계약
- pair/auth/catalog/start/error/command ack/authoritative status JSON Schema
- Teleop과 Record가 같은 앱 catalog/session에서 선택되는 계약
- camera, episode, e-stop clear와 stop/finalize reliable command 의미
- Native WSS control과 authenticated UDP data plane 분리
- WebXR test message를 native public protocol로 사용하지 않는 규칙
- protocol/session config version 1과 strict unknown-field rejection

## Review findings and corrections

| 발견 | 수정 | 재검증 |
|---|---|---|
| QR을 browser와 app이 함께 해석하면 onboarding 의미가 모호함 | Native QR을 custom URI로 고정하고 WebXR는 별도 CLI로 분리 | QR valid/invalid fixture 통과 |
| Pairing 후 reconnect와 request correlation wire가 부족함 | persistent client ID, request ID, credential auth schema 추가 | pair/auth fixture 통과 |
| Record 동작을 UDP pose event로 넣으면 유실/중복 위험 | camera/episode/e-stop clear/stop을 reliable WSS command로 고정 | command/ack fixture 통과 |
| 종료 request 즉시 저장 성공으로 오해할 수 있음 | final execution ack와 authoritative finalization state 추가 | failed-finalize status fixture 통과 |
| App에 PC path/token이 노출될 수 있음 | catalog에는 dataset profile ID만 허용하고 PC admin 경계 문서화 | schema와 leak gate 설계 검토 |

## Gate result

모든 native schema는 Draft 2020-12로 machine-readable하고 valid/invalid fixture가 있다. ADR 0009와
`NATIVE_PROTOCOL_FLOW.md`가 QR→WSS→UDP→reliable command 전체 순서를 고정한다. 이후 stage에서는 이
계약을 바꾸어 문제를 숨기지 않고 server/mock/runtime이 계약을 구현하도록 진행했다.
