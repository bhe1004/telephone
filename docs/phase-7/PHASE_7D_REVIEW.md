# Phase 7D Native Record and Camera Review

> Review date: 2026-07-16
>
> Result: Passed; Phase 7E may start

## Implemented result

- Native camera-selected session의 `PREPARING -> CONFIGURE_CAMERAS -> COMPLETE` gate
- Ubuntu CLI main-thread camera adjustment와 non-blocking camera preview pump
- START_SESSION camera selection과 CONFIGURE payload exact-match 검증
- 모든 native mutating command의 `ACCEPTED -> final ack` 실행 모델
- pairing/client별 reconnect-stable current/final command ledger
- runner가 실제 recorder operation을 끝낸 뒤 반환하는 synchronous completion
- START/FINISH/SAVE/RETRY/DISCARD 전체 episode lifecycle
- STOP_SESSION의 실제 LeRobot finalize success/failure ack
- session 종료 후에도 session ID, camera, recording과 finalization 결과를 보존하는 authoritative status
- real Front-camera dataset의 Retry, Discard, Save, duplicate Save, finalize와 fresh-process reopen

## Review findings and corrections

| 발견 | 수정 | 재검증 |
|---|---|---|
| 카메라 선택 세션도 runner가 즉시 시작될 수 있음 | UDP receiver만 열고 camera COMPLETE까지 runner/Record를 gate | unit 및 real Coordinator 통과 |
| WSS handler가 recorder queue 접수만 보고 성공할 위험 | runner completion Event를 추가해 실제 state transition 뒤 final ack | command completion test 통과 |
| long command 중 disconnect 시 final ack 유실 가능 | ACCEPTED를 ledger에 먼저 저장하고 background execution 결과를 같은 ledger에 갱신 | pending reconnect test 통과 |
| duplicate Save/Stop 재실행 위험 | pairing/client/sequence/canonical payload ledger로 현재/최종 ack replay | camera/Save call 1회 확인 |
| STOP ack가 writer close보다 먼저 나갈 위험 | ControlPlane stop과 recorder finalize 반환 뒤에만 EXECUTED | real dataset reopen 통과 |
| finalize error가 성공 UI로 보일 위험 | FAILED ack, ERROR session과 retained finalization error | injected writer failure test 통과 |
| 최초 reset의 EGL context가 다음 WSS worker에 남음 | startup thread에서 offscreen context를 release한 뒤 PREPARING 진입 | real Front camera test 재통과 |
| 기존 Phase 4 safety test가 default front camera를 암묵 선택 | camera와 무관한 테스트 request를 명시적 state-only로 분리 | related regression 40개 통과 |
| 현재 개발 env의 mixed conda/user-site Arrow stack이 두 video test 연속 실행에서 간헐 segfault | 실제 dataset reopen을 fresh process로 검증하고 recording suites를 독립 실행 | Native 1개, WebXR 3개 각각 통과 |

마지막 항목은 저장 파일 손상이 아니었다. 실패 run의 dataset도 fresh Python에서 `1 episode / 4 frames`,
state `(22,)`, front image `(3,256,256)`로 열렸다. Phase 7E doctor에서 active environment와 user-site package
혼합을 명시적으로 진단한다.

Phase 7E에서 active env에 pandas를 설치하고 pytest에도 public CLI와 같은 bootstrap을 적용한 뒤 Native와
WebXR video recording 4개를 한 프로세스에서 연속 실행해 통과했다. 이 mixed-stack 위험은 해결됐다.

## End-to-end behavior proved

```text
pair -> catalog -> START_SESSION(record, state+front)
  -> PREPARING / camera REQUIRED
  -> CONFIGURE_CAMERAS(adjust=false) / COMPLETE
  -> authenticated 50 Hz UDP
  -> START / capture / FINISH / RETRY
  -> capture / FINISH / DISCARD
  -> START / capture / FINISH / SAVE
  -> same-sequence duplicate SAVE (no second episode)
  -> STOP_SESSION ACCEPTED
  -> real writer finalize
  -> EXECUTED + finalization SUCCEEDED
  -> fresh-process LeRobotDataset reopen
```

## Automated evidence

```text
Native camera/record real round trip
  1 passed, 13 dependency warnings

Native WSS command/reconnect/finalize failure
  5 passed

UDP/native/control-plane/unit related regression
  40 passed

WebXR camera/record regression (isolated process)
  3 passed, 8 dependency warnings
```

Contract fixtures, Ruff, compileall과 `git diff --check`는 Phase 7D 종료 gate에서 다시 실행한다.

## Android handoff added in this stage

- `docs/app/ANDROID_CAMERA_AND_RECORDING.md`
- expanded `docs/app/NATIVE_PROTOCOL_FLOW.md`
- expanded `docs/app/ANDROID_APP_IMPLEMENTATION_CHECKLIST.md`
- real wire reference `tests/integration/test_native_network_recording.py`
- reliable execution reference `src/telephone/protocol/native_commands.py`
