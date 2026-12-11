# Phase 7F Android Conformance Review

> Review date: 2026-07-16
>
> Result: Passed; Phase 7 PC runtime scope is complete

## Implemented result

- Android가 실행할 schema/fixture 55개를 `android_conformance_manifest.json`으로 고정
- control/haptic typed-HMAC golden vector 4개와 preimage hex 제공
- scientific/decimal float 표현과 negative-zero normalization 교차 언어 gate
- Android fixture/HMAC/50 Hz soak/100 Hz burst 결과 JSON schema
- reference bundle과 Android-generated result를 검사하는 독립 실행 runner
- mock native sender를 50 Hz, one-pending-state conflation 모델로 수정
- 30,000 update의 deterministic 10분 상당 queue-bound 검사
- Android 자동 gate와 실제 Galaxy device gate를 분리한 handoff 문서

## Review findings and corrections

| 발견 | 수정 | 재검증 |
|---|---|---|
| Fixture 기대 결과가 Python tuple에만 있어 앱이 Python source를 읽어야 함 | 55개 전체를 versioned JSON manifest로 이동 | 누락/중복 fixture 검사 통과 |
| 기존 UDP fixture는 대부분 0이라 float 문자열/negative-zero 구현 오류를 찾기 어려움 | 4개 payload, typed preimage와 expected HMAC 추가 | Python signer와 vector 일치, 두 표현 tag/preimage 동일 |
| Mock pump의 `update()`가 호출마다 즉시 송신해 50 Hz latest-only reference와 다름 | pending state 하나만 교체하고 50 Hz tick/urgent safety wake에서 송신 | 종단간 Native Teleop/Record 재통과 |
| 앱 결과가 일부 fixture/vector만 보고해도 구조상 구분하기 어려움 | exact set coverage, duplicate, expected 판정/tag 검사 추가 | missing/wrong-tag test 통과 |
| JSON 자동 결과로 ARCore/lifecycle/vibration을 통과했다고 오해할 수 있음 | Android 자동 gate와 Galaxy device gate를 명시적으로 분리 | checklist와 conformance 문서 경계 검토 |
| 샌드박스 doctor가 LAN/path 권한 때문에 FAIL | 실제 PC 권한에서 read-only doctor 재실행 | Overall PASS, optional Torch/HF warning만 유지 |

## Automated evidence

```text
full repository regression
  170 passed, 48 third-party warnings

Phase 7 failure/recording matrix subset
  36 passed, 16 third-party warnings

native network teleop after 50 Hz pump correction
  1 passed

Android bundle/result gate tests
  6 passed

protocol contracts
  55 fixture cases + v1 data contract passed

Android reference conformance
  bundle v1, protocol v1, 55 fixtures, 4 HMAC vectors: PASS

quality gates
  Ruff, compileall and git diff check passed

telephone doctor --json with normal PC permissions
  Overall PASS; optional user-site Torch and absent HF credential warnings
```

Warnings are LeRobot/datasets NumPy conversion deprecations and TorchVision video deprecation; no test failed.

## Android handoff added in this stage

- `docs/app/ANDROID_CONFORMANCE.md`
- `contracts/v1/android_conformance_manifest.json`
- `contracts/v1/conformance/udp_hmac_vectors.json`
- `contracts/v1/conformance/android_result.schema.json`
- `scripts/phase7/run_android_conformance.py`

## Validation boundary

현재 repository에는 Android project가 없다. 따라서 `Android result=PASSED`, 실제 Galaxy ARCore 좌표,
background/screen-lock clutch release, vibration TTL과 실제 10분/50 Hz soak는 아직 실행되지 않았다. 이는
Phase 7 PC runtime 실패가 아니라 향후 Android release의 명시적 gate다. 앱은 이 결과 없이 Protocol v1
호환으로 표시하면 안 된다.
