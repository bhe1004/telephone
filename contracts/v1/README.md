# Telephone Protocol v1 Contracts

이 directory는 PC runtime과 smartphone app이 공유할 protocol fixture의 source of truth다. Python implementation과 app implementation은 같은 valid/invalid fixture를 contract test에서 사용해야 한다.

## 고정된 계약

- `protocol_version`: `1`
- `session_config_version`: `1`
- environment: `LiftCube-v0`
- robot: `Franka-v0`
- action: float32 shape `(7,)`
- required state: float32 shape `(22,)`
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

UDP contract fixture의 고정 credential은 테스트 전용
`phase4-contract-credential-0123456789abcdef`다. 제품 credential로 사용하지 않는다.

LeRobot dataset은 30 Hz이며 표준 `timestamp`는 `frame_index / 30`을 사용한다. 실제 loop jitter를 보존할 action-applied monotonic time은 사용자가 선택하는 observation이 아니라 자동 column `telephone.control_timestamp_ns`에 int64 shape `(1,)`로 저장한다. Clutch와 binary gripper operation이 모두 끝나 physics가 정지한 구간에는 frame과 timestamp가 증가하지 않으며, 다음 contiguous active-time 구간에서 `telephone.segment_index`가 증가한다.

Record episode lifecycle command는 pose UDP/WebXR latest-value packet으로 처리하면 안 된다. `START_EPISODE`, `FINISH_EPISODE`, `SAVE_EPISODE`, `RETRY_EPISODE`, `DISCARD_EPISODE`는 순서와 중복 제거가 보장되는 control channel을 사용한다. WebXR 검증 client는 persistent `command_client_id`, increasing `command_seq`, execution `command_ack`과 same-sequence retry를 사용한다. Native app용 network control endpoint는 Phase 7에서 같은 의미를 유지한다.

## Action ordering

```text
[dx, dy, dz, drx, dry, drz, gripper]
```

- translation: current EE to target error, robot base frame, meter
- rotation: rotvec of `R_target @ R_current.T`, robot base frame, radian
- gripper: `0.0=open`, `1.0=closed`

## State ordering

```text
0:7    arm_joint_position        rad
7:14   arm_joint_velocity        rad/s
14:17  ee_position_base          m
17:21  ee_quaternion_xyzw         unit quaternion
21:22  gripper_state              [0, 1]
```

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
```

Validator는 모든 valid fixture가 통과하고 모든 invalid fixture가 거부되는지 확인한다. JSON Schema만으로 표현하기 어려운 action/state finite 값과 vector length도 추가 검사한다.
