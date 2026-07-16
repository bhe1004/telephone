# ADR 0007: WebXR QR client는 공통 Telephone runtime adapter다

> 상태: Accepted
>
> 기준일: 2026-07-14

## Context

Native Android/iOS app이 아직 없는 동안 Galaxy에서 phone pose, clutch와 안전 동작을 확인할 수단이 필요하다. Root의 기존 `main.py`, `FrankaScene`, `teleop_algo`를 실행하면 새 `LiftCube-v0`, Coordinator, 공통 runner를 우회하므로 Telephone 구현을 검증하지 못한다.

## Decision

- Galaxy QR/WebXR를 `WebXRTeleopSession` transport adapter로 구현한다.
- Browser raw message는 검증 후 immutable `TeleopSnapshot`으로 변환한다.
- WebXR와 native UDP는 동일한 `PhoneActionAdapter`, `TeleopRunner`와 environment session을 사용한다.
- `telephone webxr`는 Coordinator가 `LiftCube-v0 + Franka-v0`를 `render_mode="human"`으로 생성하게 한다.
- WebXR page는 package resource이며 실행별 random QR token으로 page와 WebSocket을 보호한다.
- Cloudflare는 HTTPS secure context를 제공하는 tunnel일 뿐 environment/session 의미를 소유하지 않는다.
- 현재 CLI는 실제 앱이 없는 개발 단계의 in-process test client로 catalog의 compatible pair를 선택한다. 제품용 network pairing/catalog 선택은 Phase 7에서 추가한다.

## Consequences

- Galaxy 실기기 테스트가 새 Telephone environment/controller/session을 직접 검증한다.
- Browser와 native transport별 simulation loop가 생기지 않는다.
- WebXR 성공을 native UDP/HMAC wire protocol 성공으로 간주하지 않는다. 두 transport는 공통 runner 이후 동작만 공유하며 각각 별도 protocol test를 유지한다.
- Root legacy scene과 HTML은 새 QR 실행 경로의 dependency가 아니다.
