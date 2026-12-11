# Android Camera and Recording Implementation

이 문서는 Telephone Android 앱에서 카메라 준비와 LeRobot Record UI를 구현할 때 필요한 동작 규칙만
모은 구현 기준이다. Python 내부 코드를 읽지 않고도 앱을 만들 수 있도록 wire message, 상태 전이와
재연결 규칙을 함께 설명한다.

## 1. Source of truth

앱은 다음 v1 JSON Schema를 그대로 모델로 사용한다.

- `contracts/v1/schemas/start_session.schema.json`
- `contracts/v1/schemas/native_control_command.schema.json`
- `contracts/v1/schemas/native_command_ack.schema.json`
- `contracts/v1/schemas/native_app_status.schema.json`

WebXR의 `webxr_camera_config`, `webxr_recording`, `recording_status` message는 Android protocol이 아니다.
WebXR와 Native는 wire만 다르고 PC runtime이 만든 recording 결과와 safety 의미는 같다.

## 2. START_SESSION에서 정하는 항목

앱은 catalog에 있는 observation ID만 선택한다. `state`는 필수이고 `front`, `side`, `top` 중 최대 세
개를 추가할 수 있다. Record mode는 다음 값도 함께 보낸다.

- `task`: episode 전체에 저장할 작업 설명
- `episodes`: 저장 목표 episode 수
- `dataset_profile`: catalog가 제공한 ID
- `dataset_name`: PC dataset root 아래에 만들 안전한 이름; 경로가 아님

PC filesystem path, Hugging Face token, encoder 설정과 관리자 비밀은 앱에 보내거나 앱이 정하지 않는다.

카메라가 하나라도 선택되면 `native_session_started.state=PREPARING`이고, 앱은 아직 AR control이나
episode 버튼을 활성화하면 안 된다. 카메라가 없으면 바로 `RUNNING`이다.

## 3. Camera preparation

`native_app_status.camera_setup.state`를 기준으로 동작한다.

| State | Android 동작 |
|---|---|
| `NOT_REQUIRED` | 바로 Teleop/Record 준비 가능 |
| `REQUIRED` | `CONFIGURE_CAMERAS` 한 번 전송 |
| `CONFIGURING` | PC 작업 중 표시, control과 episode 버튼 비활성화 |
| `COMPLETE` | UDP/AR control과 Record 버튼 활성화 가능 |
| `CANCELED` | PC에서 취소됨; 사용자가 다시 요청할 수 있음 |
| `ERROR` | error를 표시하고 PC 문제 해결 후 다시 요청 |

명령 payload의 `camera_ids`는 START_SESSION의 camera observation과 순서까지 정확히 같아야 한다.

```json
{
  "camera_ids": ["front"],
  "adjust_on_pc": true
}
```

`adjust_on_pc=false`는 환경의 현재/default pose를 그대로 확정한다. `true`이면 Ubuntu PC에 카메라 조정
창이 열리고 PC 사용자가 완료하거나 취소한다. 앱은 로컬 timer로 완료를 추측하지 않고 최종 command
ack와 authoritative camera status를 모두 확인한다.

## 4. Reliable command envelope

카메라, emergency-stop clear, episode와 session 종료는 모두 pinned WSS의
`native_control_command`로 보낸다. 하나의 앱 설치는 persistent `client_id`와 단조 증가하는
`command_seq`를 사용한다.

전송 전에 다음 두 값을 durable storage에 한 transaction으로 저장한다.

1. 전송할 exact command JSON
2. 다음에 사용할 sequence

Ack 의미는 다음과 같다.

- `ACCEPTED`: 서버 queue/ledger에 들어갔을 뿐 실행 완료가 아니다.
- `EXECUTED`: 실제 PC 작업이 끝났다.
- `REJECTED`: 잘못된 session, camera selection 또는 현재 recording state 때문에 실행할 수 없다.
- `FAILED`: camera 작업, writer 또는 dataset finalize가 실행 중 실패했다.

`ACCEPTED` 뒤에는 버튼을 pending으로 유지한다. WSS가 끊기면 credential로 다시 인증하고 저장해 둔
동일 JSON을 동일 `command_seq`로 보낸다. request ID, command, payload를 바꾸면 sequence conflict다.
최종 ack를 받으면 pending command를 삭제하고 UI는 이어서 받은 `native_app_status`로 갱신한다.

## 5. Record state machine

앱 버튼은 `native_app_status.recording.state`로만 활성화한다.

```text
READY
  -> START_EPISODE -> ARMED
ARMED / CAPTURING / PAUSED
  -> FINISH_EPISODE -> REVIEW
REVIEW
  -> SAVE_EPISODE -> READY or COMPLETE
  -> RETRY_EPISODE -> ARMED (기존 take 폐기 후 새 take가 즉시 시작됨)
ARMED / CAPTURING / PAUSED / REVIEW / FAILED
  -> DISCARD_EPISODE -> READY
```

각 상태의 의미:

- `ARMED`: episode가 열렸지만 Hold로 기록한 frame이 아직 없을 수 있다.
- `CAPTURING`: Hold 또는 gripper operation으로 30 Hz active-time frame을 기록 중이다.
- `PAUSED`: simulation physics와 dataset 시간이 함께 멈춰 있다.
- `REVIEW`: 저장 전 검토 상태다. Save 또는 Retry를 명시적으로 선택한다.
- `COMPLETE`: 목표 episode 수만큼 저장했다.
- `FAILED`: 현재 take 또는 writer operation이 실패했다. error를 숨기지 않는다.

빈 episode는 Finish할 수 없다. Retry는 이미 Save된 episode를 지우지 않으며 현재 unsaved take만
교체한다. Save command의 동일-sequence retry는 episode를 두 번 저장하지 않는다.

앱은 frame을 만들거나 timestamp를 보내지 않는다. UDP pose를 계속 50 Hz로 보내고 PC runtime이 Hold가
유효한 control step만 30 Hz dataset frame으로 기록한다.

## 6. End Session and dataset finalization

`STOP_SESSION`은 이미 Save된 episode를 LeRobot dataset으로 finalize한다. 현재 `REVIEW`, active 또는
failed take를 자동 Save하지 않는다.

```text
STOP_SESSION sent
  -> command ack ACCEPTED
  -> native_app_status.session_state=FINALIZING
  -> final EXECUTED + finalization.state=SUCCEEDED
     or FAILED + finalization.state=FAILED
```

앱은 final `EXECUTED`와 `finalization.state=SUCCEEDED`를 모두 보기 전에는 “저장 완료”를 표시하면 안
된다. 실패하면 `session_state=ERROR`, 원래 session ID와 finalization error가 authoritative status에
남는다. PC 사용자에게 `telephone dev recover DATASET_PATH` 같은 복구 작업이 필요할 수 있음을 안내하되,
Android 앱이 PC path를 조합하거나 복구 명령을 실행하지 않는다.

## 7. Android lifecycle rules during Record

Camera/Record control channel과 별개로 UDP safety 규칙은 항상 유지한다.

- `onPause`, `onStop`, 화면 잠금, AR tracking loss에서 즉시 Hold false
- vibration 즉시 중지
- WSS pending command는 삭제하지 않음
- reconnect 뒤 authoritative status를 받은 후 버튼 재구성
- `FINALIZING` 중 앱이 background로 가도 같은 STOP command를 새 sequence로 다시 만들지 않음
- e-stop은 UDP로 즉시 latch하고 해제만 reliable `CLEAR_EMERGENCY_STOP` 사용

## 8. Implementation acceptance checklist

- 카메라 선택과 CONFIGURE payload가 exact match한다.
- `COMPLETE` 전에는 AR control과 episode 버튼이 비활성화된다.
- 모든 mutating command를 전송 전에 영구 저장한다.
- `ACCEPTED`를 성공으로 표시하지 않는다.
- reconnect retry가 동일 request ID, sequence, session, command와 payload를 사용한다.
- Retry 뒤 `ARMED`, Discard 뒤 `READY`, Save 뒤 `READY/COMPLETE`를 처리한다.
- duplicate Save와 duplicate Stop을 두 번 실행하지 않는다.
- finalize failure에서 dataset success UI가 절대 표시되지 않는다.
- 앱 로그에 pairing secret, credential 또는 UDP HMAC key를 남기지 않는다.

PC-side executable reference는
`tests/integration/test_native_network_recording.py`와
`src/telephone/conformance/native_mock_client.py`다.
