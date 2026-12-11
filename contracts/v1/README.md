# Telephone Protocol v1 Contracts

이 directory는 PC runtime과 smartphone app이 공유할 protocol fixture의 source of truth다. Python implementation과 app implementation은 같은 valid/invalid fixture를 contract test에서 사용해야 한다.

## 고정된 계약

- `protocol_version`: `1`
- `session_config_version`: `1`
- environment: `LiftCube-v0`
- robot: `Franka-v0`, `UR5e-v0`, `SO101-v0`, `OpenArm-v0` (`data_contract.json`의 `robots` 표)
- action: float32, 팔마다 7개 값 블록을 로봇의 팔 순서대로 잇는다. 팔이 하나면 `(7,)`, 둘이면 `(14,)`
- required state: float32, 팔마다 `2n + 8`개 값 블록을 잇는다 (n = 팔당 관절 수).
  Franka `(22,)`, UR5e `(20,)`, SO-101 `(18,)`, OpenArm `(44,)`
- default observations: `state + front`
- haptic modes: `NONE`, `BODY_COLLISION`, `GRASP_HOLD`
- haptic `intensity`: finite normalized `[0, 1]`; `NONE=0`, active mode는 `(0, 1]`
- pairing offer와 credential은 각각 1회용 secret과 만료 시간을 갖는다.
- 만료된 offer는 자동 교체하며 active session 중 credential 만료는 session 안전 종료 후 재-pairing으로 이어진다.
- session start 결과는 `session_started` 또는 field-level `session_rejected`다.
- Teleop/Record mode 모두 observations를 선택할 수 있고, 생략하면 catalog의 required/default 항목을 사용한다.
- `front`, `side`, `top` world camera 중 최대 3개를 선택할 수 있으며 `state`는 항상 필요하다.
- `haptics_enabled=true`는 runtime catalog가 haptic mode를 광고할 때만 허용한다.
- coordinator event는 monotonic `sequence`와 version을 갖는다.
- Native UDP control/feedback은 JSON 직렬화와 독립적인 고정 typed preimage와 session-derived HMAC-SHA256 tag를 사용한다.
- Native app onboarding은 `telephone://pair` QR의 pinned WSS endpoint를 사용하며 WebXR URL/token과
  protocol을 공유하지 않는다.
- Native app의 camera, recording, e-stop clear와 stop/finalize는 persistent client ID, increasing
  sequence와 execution acknowledgement가 있는 reliable control command다.

UDP contract fixture의 고정 credential은 테스트 전용
`phase4-contract-credential-0123456789abcdef`다. 제품 credential로 사용하지 않는다.

LeRobot dataset은 30 Hz이며 표준 `timestamp`는 `frame_index / 30`을 사용한다. 실제 loop jitter를 보존할 action-applied monotonic time은 사용자가 선택하는 observation이 아니라 자동 column `telephone.control_timestamp_ns`에 int64 shape `(1,)`로 저장한다. Clutch와 binary gripper operation이 모두 끝나 physics가 정지한 구간에는 frame과 timestamp가 증가하지 않으며, 다음 contiguous active-time 구간에서 `telephone.segment_index`가 증가한다.

Record episode lifecycle command는 pose UDP/WebXR latest-value packet으로 처리하면 안 된다. `START_EPISODE`, `FINISH_EPISODE`, `SAVE_EPISODE`, `RETRY_EPISODE`, `DISCARD_EPISODE`는 순서와 중복 제거가 보장되는 control channel을 사용한다. WebXR 검증 client는 persistent `command_client_id`, increasing `command_seq`, execution `command_ack`과 same-sequence retry를 사용한다. Native app network control endpoint도 persistent `client_id`, increasing `command_seq`, final execution ack와 same-sequence retry로 같은 의미를 구현한다.

## Native app network contract

Phase 7 native app은 다음 app-facing schema를 사용한다.

- `native_pairing_qr`: app-only QR, WSS endpoint와 TLS certificate pin
- `native_pairing_request`와 `native_pairing_result`: one-time secret 제출과 correlated credential 응답
- `native_authentication_request/result`: credential reconnect
- `native_catalog_request`와 `native_catalog_response`: correlated authenticated catalog 요청/응답
- `native_error_response`: request ID와 stable error code를 가진 공통 오류
- `start_session`과 `native_session_started`: Teleop/Record 선택 및 routable UDP endpoint
- `native_control_command`과 `native_command_ack`: camera, recording, e-stop clear, stop/finalize
- `native_app_status`: reconnect 가능한 authoritative session/camera/record/finalization snapshot

Reliable WSS control과 authenticated UDP data plane의 전체 순서는
`docs/app/NATIVE_PROTOCOL_FLOW.md`를 따른다. WebXR의 `webxr_control`, `webxr_recording`과
`webxr_camera_config`는 native schema가 아니다.

## Action ordering

팔 하나의 블록:

```text
[dx, dy, dz, drx, dry, drz, gripper]
```

팔이 둘인 로봇(`OpenArm-v0`)은 `left` 블록 뒤에 `right` 블록이 온다. action id는
`telephone.cartesian_corrective.multi_arm.v1`이고 필드 이름 앞에 `left.`/`right.`가 붙는다.

- translation: current EE to target error, robot base frame, meter
- rotation: rotvec of `R_target @ R_current.T`, robot base frame, radian
- gripper: `0.0=open`, `1.0=closed`

## State ordering

관절이 n개인 팔 하나의 블록(Franka는 n = 7):

```text
0:n          arm_joint_position        rad
n:2n         arm_joint_velocity        rad/s
2n:2n+3      ee_position_base          m
2n+3:2n+7    ee_quaternion_xyzw        unit quaternion
2n+7:2n+8    gripper_state             [0, 1]
```

팔이 둘이면 `left` 블록 뒤에 `right` 블록이 온다.

## Mock client definition

Native app transport가 구현되기 전에는 다음 deterministic mock client를 사용한다.

1. pairing fixture의 session ID와 credential placeholder를 받는다.
2. `runtime_catalog.valid.json`을 수신한 것으로 처리한다.
3. `start_session.teleop.valid.json` 또는 `start_session.record.valid.json`을 보낸다.
4. `teleop_snapshot.valid.json`을 increasing `packet_seq`/`pose_seq`로 전송한다.
5. runtime이 보낸 `haptic_state.valid.json` 형식의 feedback을 검증한다.
6. session stop 후 sequence/reference를 폐기한다.

Mock client는 network timing 성능을 대표하지 않는다. schema, lifecycle과 failure response를 고정하는 역할만 한다.

## Validation

```bash
python scripts/phase0/validate_contracts.py
python scripts/phase7/run_android_conformance.py
```

Validator는 모든 valid fixture가 통과하고 모든 invalid fixture가 거부되는지 확인한다. JSON Schema만으로 표현하기 어려운 action/state finite 값과 vector length도 추가 검사한다.

`android_conformance_manifest.json`은 앱이 실행해야 할 55개 fixture와 기대 결과를 고정한다.
`conformance/udp_hmac_vectors.json`은 scientific/decimal float와 negative zero를 포함한 typed-HMAC
golden vector다. Android test가 생성한 fixture/HMAC/50 Hz soak/100 Hz burst 결과는 다음 명령으로
release gate를 실행한다.

```bash
python scripts/phase7/run_android_conformance.py \
  --result PATH/TO/android-conformance-result.json
```

결과 형식과 실제 Galaxy device gate는 `docs/app/ANDROID_CONFORMANCE.md`를 따른다. Fixture credential과
golden tag는 test source set 전용이며 release APK에 포함하면 안 된다.
