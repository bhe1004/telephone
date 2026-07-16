# Phase 3 구현 보고서

> 상태: 검토 대기
>
> 기준일: 2026-07-13

## 구현 범위

Phase 3은 phone app과 runtime 사이의 control plane을 완성했다.

- Environment/robot registry 기반 runtime catalog
- 1회용 pairing offer와 수명 제한 credential
- Teleop/Record `START_SESSION` field-level validation
- Single active session lifecycle과 rollback/cleanup
- Versioned lifecycle event journal
- 실제 Coordinator에 연결되는 in-process mock app

## App에 노출되는 선택

Teleop mode는 environment와 robot만 받으며 observation은 runtime 기본값을 사용한다. Record mode는 여기에 observation 목록, task, episode 수, dataset profile과 dataset name을 받는다. Local output path, controller gain과 같은 운영자 설정은 catalog에 싣지 않고 app 요청에서도 거부한다.

현재 catalog capability는 다음 구현 상태를 정직하게 반영한다.

```text
modes         = [teleop, record]
transports    = []
haptic_modes  = []
```

`record`는 session configuration mode이며 아직 LeRobot dataset을 기록한다는 뜻은 아니다. Native UDP는 Phase 4, haptic feedback은 Phase 5, dataset writer는 Phase 6에서 capability와 실제 동작을 함께 추가한다.

## Lifecycle

```text
COORDINATOR_READY
  -> APP_PAIRED
  -> CATALOG_SENT
  -> START_SESSION_REQUESTED
  -> SESSION_STARTING
  -> SESSION_RUNNING
  -> SESSION_FINISHING
  -> SESSION_STOPPED
```

Environment는 인증과 요청 검증을 모두 통과한 뒤에만 생성한다. 생성/reset 실패 시 resource와 session owner를 rollback한다. 정상 종료 뒤에는 pairing을 유지해 다른 session을 다시 시작할 수 있으며, runtime 종료 시 credential을 폐기한다.

Pairing offer는 만료되면 자동으로 교체된다. Credential이 active session 중 만료되면 watchdog이 environment를 종료하고 session owner를 해제한 뒤 새 pairing offer를 발급한다. 따라서 pairing 만료 복구를 위해 runtime을 재시작할 필요가 없다.

## Protocol 계약

Phase 0 fixture에 pairing offer/accepted, session started/rejected와 control event schema를 추가했다. 모든 response는 protocol version을 포함하고 session 설정에는 별도의 `session_config_version`을 사용한다. 현재 총 22개의 valid/invalid fixture를 검증한다.

재검토에서 JSON Schema와 runtime validation을 대조해 Teleop observation override는 양쪽에서 동일하게 거부하고, Record observation 생략은 양쪽에서 catalog default로 처리하도록 통일했다. `haptic_modes`가 빈 runtime은 `haptics_enabled=true` 요청을 field-level 오류로 거부한다.

## 검증 결과

- 전체 테스트: 59 passed
- Line coverage: 86%
- Protocol fixture: 22개 통과
- Ruff check/format 통과
- 실제 MuJoCo Teleop/Record session을 mock app으로 순차 실행
- Invalid request 복구, concurrent start 거부, duplicate stop, restart credential 무효화 검증
- Pairing/catalog만 수행할 때 MuJoCo가 import되지 않음을 subprocess에서 검증
- 별도 경로에 설치한 wheel에서 pairing, catalog, MuJoCo session start/stop 검증

## 재검토 수정

- 만료된 pairing offer 자동 교체
- Active session 중 credential 만료 시 environment 종료, owner 해제와 재-pairing offer 발급
- Schema/runtime의 Teleop observation 거부 및 Record default observation 동작 통일
- 광고되지 않은 haptic enable 요청 거부
- `START_SESSION_REQUESTED` event 추가 및 lifecycle 문서 통일
- Session state와 active resource를 하나의 lock에서 읽는 atomic status snapshot

## 의도적으로 남긴 경계

- Mock app은 in-process이며 LAN/UDP app transport가 아니다.
- Record session은 아직 frame이나 dataset을 저장하지 않는다.
- Haptic capability와 contact state는 아직 제공하지 않는다.
- QR 표시, discovery와 사용자용 onboarding은 이후 dashboard/transport 단계에 속한다.
- Credential은 process memory에만 존재하고 runtime 재시작 시 폐기된다.

이 경계 밖의 기능을 Phase 3 capability로 광고하지 않는다.
