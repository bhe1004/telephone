# ADR 0004: Phase 3 control-plane boundary

- Status: Accepted
- Date: 2026-07-13

## Context

Telephone의 유료 phone app은 긴 CLI 설정 없이 runtime이 실제 제공하는 환경, 로봇과 observation을 조회하고 session을 시작해야 한다. Phase 3은 아직 native UDP motion transport, haptic feedback와 LeRobot writer를 구현하지 않으므로, app 제어 계약과 이후 phase의 data plane을 구분해야 한다.

## Decision

- Pairing과 session API는 transport-independent Python control plane으로 구현한다.
- Pairing offer에는 무작위 1회용 secret과 5분 만료 시간을 사용하고, 성공 시 1시간 수명의 in-memory credential을 발급한다.
- Expired offer는 watchdog/control request가 새 offer로 자동 교체한다. Active session 중 credential이 만료되면 environment를 안전 종료한 후 새 pairing offer를 발급한다.
- Secret과 credential은 `repr`, status와 catalog에 노출하지 않는다.
- Runtime catalog는 environment/robot registry에서 매번 생성하며 실제로 구성 가능한 pair만 제공한다.
- 아직 구현되지 않은 transport와 haptic capability는 빈 목록으로 보낸다.
- `START_SESSION`은 protocol/config version, environment, robot, mode와 mode별 field를 한 번에 검증하고 field-level 오류를 반환한다.
- Record observation을 생략하면 catalog default를 사용하고, Teleop observation override와 광고되지 않은 haptic enable 요청은 거부한다.
- Local path, controller gain 같은 admin field는 app 요청에서 거부한다.
- Environment는 인증되고 유효한 요청 뒤에만 생성한다.
- 한 번에 하나의 active session만 허용하고 생성 실패 시 owner와 resource를 모두 rollback한다.
- Session stop은 같은 session ID에 대해 idempotent하며, bounded event journal이 monotonic sequence로 lifecycle event를 보존한다.
- Coordinator status는 session owner lock 안에서 session state와 active resource를 하나의 snapshot으로 만든다.
- Native app이 없어도 동일 계약을 실행하는 in-process mock client를 제공한다.

## Consequences

- Record mode는 설정과 environment session까지만 구성하며 아직 dataset을 쓰지 않는다.
- Phase 4에서 packet authentication과 UDP data plane을 현재 credential/session 경계에 연결한다.
- QR/LAN discovery와 실제 phone onboarding은 transport 및 dashboard phase에서 추가한다.
- Runtime 재시작 시 모든 pairing credential이 의도적으로 무효화된다.

## Verification

- Versioned schema/fixture 22개 검증
- 실제 MuJoCo Teleop/Record mock session 실행
- Invalid request 뒤 정상 request 복구, concurrent start 거부와 duplicate stop 검증
- Pairing/catalog 단계에서 MuJoCo를 import하지 않는 subprocess 검증
- 별도 경로에 설치한 wheel에서 pairing, catalog, MuJoCo session start/stop 검증
- 전체 test suite 59개 및 86% line coverage 통과
