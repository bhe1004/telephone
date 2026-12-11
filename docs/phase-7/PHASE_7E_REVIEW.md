# Phase 7E Zero-setup Onboarding and Dashboard Review

> Review date: 2026-07-16
>
> Result: Passed; Phase 7F may start

## Implemented result

- config file이 없는 clean XDG profile에서 bare Coordinator start와 native app-only QR pairing
- `config_version: 1`과 PC-local dataset profile ID→path mapping
- legacy versionless `dataset_root` read와 다음 save 시 v1 atomic migration
- catalog에는 dataset profile ID만 노출하고 recorder는 선택된 PC profile root 사용
- localhost dashboard의 advertised LAN host/default dataset root 설정
- random process-local CSRF, JSON-only/64 KiB limit와 mode `0600` config save
- 설정 저장 후 partial hot-apply 대신 명시적 `restart_required`
- HF credential 값 비노출, PC environment presence만 dashboard/doctor에 표시
- LAN auto-selection과 active environment binary stack doctor 진단
- app catalog/status의 path, HF token과 dashboard admin token 비노출 gate

## Review findings and corrections

| 발견 | 수정 | 재검증 |
|---|---|---|
| version 없는 단일 dataset_root는 profile 확장/이동이 어려움 | v1 `dataset_profiles`와 legacy read migration | config round-trip 통과 |
| dashboard status만 있고 PC 설정을 저장할 수 없음 | localhost settings GET/PUT와 strict validator 추가 | 실제 HTTP save/reload 통과 |
| localhost라도 cross-site form POST 위험 | random CSRF header와 JSON-only PUT 적용 | token 없는 요청 403 확인 |
| dashboard 변경을 실행 중 일부만 적용하면 network/session 불일치 | file에 저장하고 restart_required만 반환 | Coordinator restart 설정 확인 |
| HF token을 dashboard/app model에 넣을 위험 | 값은 env/secret-store PC 경계, presence만 직렬화 | synthetic secret 비노출 확인 |
| LAN probe socket 생성이 금지되면 doctor 자체가 중단 | socket 생성 OSError도 diagnostic failure로 변환 | sandbox unit test 통과 |
| conda NumPy/PyArrow + user-site Pandas 혼합이 간헐 segfault | active env pandas 설치, doctor gate와 pytest runtime bootstrap | 연속 video recording 4개 통과 |

## Zero-setup gate proved

clean profile test는 config/data directory가 없는 상태에서 Coordinator를 한 번 시작하고 다음을 public
wire만으로 수행했다.

```text
telephone://pair -> pinned WSS pair -> catalog -> authoritative IDLE status
```

종료 후에도 config/dataset directory는 자동 생성되지 않았다. app-visible JSON에는 temp/home path,
`dataset_root`, synthetic `HF_TOKEN` 값과 dashboard CSRF token이 없었다.

## Automated evidence

```text
config/profile/catalog migration
  28 passed

dashboard/config/doctor/coordinator
  26 passed

clean-profile native onboarding
  1 passed

Native + WebXR recording in one active-env process
  4 passed, dependency deprecation warnings only

telephone doctor --json
  Overall PASS; optional Torch/HF warnings remain
```

## Android handoff added in this stage

- `docs/app/ANDROID_ONBOARDING_AND_PC_BOUNDARIES.md`
- expanded `docs/app/ANDROID_APP_IMPLEMENTATION_CHECKLIST.md`
- versioned config/profile examples and troubleshooting keys
- executable leak gate `tests/integration/test_zero_setup_onboarding.py`
