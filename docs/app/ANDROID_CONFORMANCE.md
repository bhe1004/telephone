# Telephone Android Conformance 및 Release Gate

> 대상: Telephone Protocol v1을 구현하는 Android 앱 개발자
>
> PC runtime 기준일: 2026-07-16

이 문서와 `contracts/v1`만으로 Android 앱의 protocol 호환성 검사를 구성할 수 있다. Python source를
읽을 필요는 없다. 다만 실제 Galaxy 기기의 ARCore, lifecycle과 vibration 동작은 JSON 결과만으로
증명할 수 없으므로 마지막 device gate를 별도로 통과해야 한다.

## 1. 입력 artifact

Android test project에는 다음 파일을 version 그대로 복사하거나 repository test resource로 연결한다.

| 파일 | 용도 |
|---|---|
| `contracts/v1/android_conformance_manifest.json` | 검사할 schema/fixture 55개와 기대 ACCEPT/REJECT 목록 |
| `contracts/v1/schemas/*.schema.json` | runtime WSS/UDP JSON Schema |
| `contracts/v1/fixtures/*.json` | valid/invalid 공통 입력 |
| `contracts/v1/conformance/udp_hmac_vectors.json` | Kotlin/Python typed-HMAC golden vector 4개 |
| `contracts/v1/conformance/android_result.schema.json` | 앱 test가 내보낼 최종 결과 형식 |

Manifest의 `bundle_version`, `protocol_version`, `session_config_version` 중 하나라도 앱 지원 범위와
다르면 test를 중단한다. 이름에 `valid`가 들어갔다는 이유로 판정하지 말고 manifest의 `expected`를
사용한다.

## 2. JVM fixture test

Local JVM test에서 manifest의 모든 `fixture_cases`를 순회한다.

1. `schema`를 Draft 2020-12 validator에 등록한다.
2. `fixture` JSON을 앱의 실제 serializer/model/parser 경로로 읽는다.
3. Schema뿐 아니라 앱 model의 enum, required field와 version 검사까지 수행한다.
4. `expected=ACCEPT`는 성공, `expected=REJECT`는 반드시 거부되어야 한다.
5. 각 결과를 `fixture_results`에 정확히 한 번 기록한다.

Unknown field를 조용히 버린 뒤 ACCEPT로 기록하면 안 된다. Protocol v1 wire schema는
`additionalProperties=false`이며, 앱 model도 같은 기준으로 실패해야 한다.

## 3. Kotlin UDP HMAC test

`udp_hmac_vectors.json`의 credential은 test 전용이다. APK의 main/release source set, resource, log에
포함하면 안 된다.

각 vector에서 앱의 실제 UDP signer로 `payload`를 서명하고 lowercase 64자리 `auth_tag`를
`udp_hmac_results`에 기록한다. 문제를 분리할 때는 앱이 만든 typed preimage bytes를
`expected_preimage_hex`와 먼저 비교한다.

특히 다음 두 vector는 tag와 preimage가 같아야 한다.

- `control_scientific`: `1e-7`, `-0.0`
- `control_decimal`: `0.0000001`, `+0.0`

이는 JSON 문자열을 HMAC 입력으로 사용하지 않았고 `-0.0`을 `+0.0`으로 정규화했음을 검증한다.

## 4. 50 Hz soak와 100 Hz burst

이 측정은 Android sender의 실제 coroutine/channel을 사용한 instrumented test 또는 debug device
test여야 한다. 손으로 숫자를 작성하면 release evidence로 인정하지 않는다.

50 Hz soak 합격 조건:

- 실제 경과 시간 600초 이상
- 송신 시도 30,000개 이상
- outbound pending queue 최대 깊이 1 이하
- 밀린 옛 pose 송신 0개
- pose producer가 sender보다 빠를 때 pending 값은 최신 pose로 교체

100 Hz burst 합격 조건:

- 100 Hz로 100개 이상 시도
- pending queue 최대 깊이 1 이하
- 옛 pose 송신 0개
- runtime이 마지막 pose에 수렴

Kotlin에서는 capacity가 계속 늘어나는 일반 `Channel`이나 frame마다 새 coroutine을 만드는 구조를
사용하지 않는다. Conflated channel 또는 동등한 atomic latest slot 하나를 사용하고, queue depth와
교체 횟수를 test build에서 계측한다. E-stop/background/clutch release 같은 안전 edge는 즉시 깨우되
옛 pose queue를 배출해서는 안 된다.

PC repository는 별도로 다음을 자동 검증한다.

- 30,000 update의 deterministic latest-slot test
- 실제 localhost UDP 100 Hz/100 packet burst
- 200 ms timeout, duplicate/reorder와 reconnect replay 거부

이 PC 검사는 Android 10분 device soak를 대체하지 않는다.

## 5. 결과 파일과 PC 검사

Android test는 `android_result.schema.json` 형식의 JSON 하나를 생성한다. 핵심 구조는 다음과 같다.

```text
type: android_conformance_result
bundle_version: 1
protocol_version: 1
implementation / implementation_version
fixture_results: manifest의 55개 fixture 각각 {fixture, accepted}
udp_hmac_results: golden vector 4개 각각 {id, auth_tag}
soak_result: duration/rate/attempts/max queue/stale count
burst_result: rate/attempts/max queue/stale count/latest delivered
```

Android build artifact를 PC로 복사한 뒤 repository root에서 실행한다.

```bash
python scripts/phase7/run_android_conformance.py
python scripts/phase7/run_android_conformance.py \
  --result PATH/TO/android-conformance-result.json
```

첫 명령은 frozen bundle 자체의 누락/drift를 검사한다. 두 번째 명령은 Android 결과가 fixture 55개와
HMAC vector 4개를 빠짐없이 포함하는지, 판정/tag가 맞는지, soak/burst 기준을 충족하는지 검사한다.
최종 출력의 `Android result=PASSED`가 자동 conformance gate다.

CI용 JSON 출력:

```bash
python scripts/phase7/run_android_conformance.py \
  --result PATH/TO/android-conformance-result.json --json
```

Exit code `0`만 합격이다. 결과 파일은 APK/AAB hash, Git commit과 함께 release artifact로 보관한다.

## 6. Failure matrix

| 실패 조건 | PC runtime 자동 검증 | Android release에서 추가로 확인할 결과 |
|---|---|---|
| QR 만료/잘못된 certificate pin | 만료와 pin mismatch 연결 거부 | secret 전송 전 차단, 명확한 재스캔 UI |
| credential 만료/두 번째 client | 인증 거부와 single-client policy | control 비활성화, 새 pairing 안내 |
| schema/version 오류 | 모든 invalid fixture 거부 | 실제 app parser도 같은 fixture 거부 |
| HMAC tamper/잘못된 session | packet 미적용 | signer golden vector 및 오류 UI |
| duplicate/reorder/replay | stale metric 증가, latest state 유지 | 과거 pose 재전송 없음 |
| 200 ms UDP timeout | action 정지와 TIMEOUT status | clutch false, 재개 전 release 요구 |
| tracking loss/background/screen lock | PAUSED와 release gate | lifecycle callback 즉시 clutch false/haptic stop |
| e-stop 및 clear | latch, authenticated clear, release gate | local latch를 status 전 임의 해제 금지 |
| haptic stale/TTL | seq/tag/TTL contract | Galaxy 진동이 TTL 뒤 실제 중지 |
| camera mismatch/cancel/error | runner/record 시작 차단 | COMPLETE 전 AR/Hold/Episode 비활성화 |
| command duplicate/conflict/stale | 1회 실행 ledger | pending command byte-equivalent retry |
| WSS reconnect 중 pending command | final ack replay | authoritative status 전 버튼 재활성화 금지 |
| dataset finalize 실패 | FAILED ack/status, success 비표시 | 저장 성공 화면 금지, 복구 안내 |
| session stop | server/socket/runner bounded stop | UDP/WSS/ARCore/vibration/key 전부 정리 |

## 7. Galaxy device gate

자동 결과가 PASSED여도 아래 항목은 실제 지원 Galaxy 기기에서 확인한다.

- portrait/landscape 모두 phone forward/right/up이 robot forward/right/up과 일치
- touch cancel, notification, 전화 수신, Home, 화면 잠금에서 robot motion과 vibration 즉시 정지
- ARCore `PAUSED`/`STOPPED`에서 clutch가 false이고 자동 재개하지 않음
- e-stop 버튼을 한 번의 동작으로 누를 수 있고 clear 뒤 physical release가 필요함
- collision/grasp vibration의 우선순위, amplitude fallback과 TTL stop
- camera setup 중 AR control이 시작되지 않음
- Save/Retry/Discard와 Stop/finalize 실패 UI가 authoritative status와 일치
- 10분 soak 동안 온도, 배터리, GC와 network 변화에도 queue가 증가하지 않음

이 결과는 `ANDROID_APP_IMPLEMENTATION_CHECKLIST.md`에 체크하고 기기 모델, Android/ARCore 버전,
앱 commit, PC runtime commit을 함께 기록한다.

## 8. 현재 검증 경계

Phase 7 PC runtime과 network-only mock은 위 server/data/record 경로를 구현하고 자동 검증한다. 현재
repository에는 Android project가 없으므로 실제 Galaxy 결과 JSON과 device gate는 아직 존재하지
않는다. 앱 구현 시 이 두 항목을 통과해야만 “Telephone Protocol v1 호환”으로 표시할 수 있다.
