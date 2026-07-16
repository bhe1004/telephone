# ADR 0005: Authenticated UDP teleoperation wire protocol

- Status: Accepted
- Date: 2026-07-13

## Context

Phase 4의 native app 경로는 50 Hz control과 100 Hz burst를 낮은 지연으로 처리해야 한다. UDP는 연결과 전달을 보장하지 않으므로 Telephone이 packet 위조, replay, reorder, duplicate, reconnect, endpoint 변경과 feedback destination을 직접 정의해야 한다. Pairing credential을 wire에 그대로 보내거나 인증되지 않은 LAN packet을 robot command로 적용할 수는 없다.

## Decision

- Control과 feedback은 UTF-8 JSON UDP unicast를 사용한다.
- 모든 datagram은 4,096 byte 이하이고 unknown/missing field를 거부한다.
- HMAC preimage는 JSON text가 아니라 message type별 고정 field order를 사용한다. Integer는 unsigned 64-bit big-endian, float는 finite IEEE-754 float64 big-endian, boolean은 1 byte, string은 4-byte big-endian length와 UTF-8 bytes로 encode한다. Nullable timestamp는 presence byte를 앞에 둔다.
- `-0.0`은 `+0.0`으로 normalize하고 NaN과 Infinity는 허용하지 않는다. 따라서 Kotlin/Swift/Python의 JSON key order나 float 문자열 표기가 달라도 같은 typed payload는 같은 tag를 만든다.
- Session key는 `HMAC-SHA256(pairing_credential, "telephone-udp-v1:" + session_id)`로 파생한다.
- `auth_tag`는 session key로 typed preimage를 HMAC-SHA256한 64자 lowercase hex다.
- Control wire type은 `udp_control`, feedback wire type은 `udp_haptic`이다. 내부 normalized type인 `teleop_snapshot`과 `haptic_state`와 구분한다.
- Runtime은 decode/shape/version/session 검사, HMAC 인증, sequence 검사 순서로 통과한 packet만 publish한다.
- 첫 packet과 timeout 뒤 packet은 인증된 `SESSION_STARTED`여야 한다. Reconnect의 source timestamp는 이전에 관측한 값보다 커야 해 captured session-start replay를 거부한다.
- `packet_seq`는 엄격히 증가한다. `pose_seq`는 감소할 수 없고 같은 값은 gripper/event heartbeat만 갱신한다.
- Sequence와 timestamp는 signed 64-bit non-negative 범위다. 서로 다른 device의 monotonic clock epoch를 비교하지 않고 runtime receive time과 sequence로 timeout/freshness를 판단한다.
- Emergency stop은 정상 packet만으로 해제되지 않는다. 인증된 control-plane clear 뒤에도 실제 `CLUTCH_RELEASED`가 필요하다.
- Feedback은 가장 최근의 인증되고 fresh한 control source endpoint로만 보낸다.
- Control과 feedback 모두 latest-value slot 하나만 사용하며 packet queue를 만들지 않는다.

Control preimage field order:

```text
"telephone-udp-control-v1\0"
protocol_version, packet_seq, pose_seq, optional source_timestamp_ns,
session_id, session_active, clutch, emergency_stop,
position_m[0:3], orientation_xyzw[0:4], gripper, tracking_state, event
```

Haptic preimage field order:

```text
"telephone-udp-haptic-v1\0"
protocol_version, session_id, feedback_seq, source_timestamp_ns, mode, intensity, ttl_ms
```

## Consequences

- HMAC은 무결성과 송신자 인증을 제공하지만 payload를 암호화하지 않는다. 첫 release의 UDP 경로는 paired local network를 전제로 한다.
- Packet loss는 다음 latest state로 수렴하고 0.2초 동안 fresh packet이 없으면 zero corrective action으로 전환한다.
- 새 pairing/session은 새 session ID와 derived key를 사용하므로 이전 session packet과 endpoint를 재사용하지 않는다.
- Remote/public transport는 Phase 8의 authenticated secure WebSocket 경로를 사용한다.

## Compatibility and test vector

`contracts/v1/schemas/udp_control.schema.json`과 `udp_haptic.schema.json`이 v1 wire source of truth다. `contracts/v1/fixtures`의 valid fixture는 테스트 전용 credential `phase4-contract-credential-0123456789abcdef`으로 서명되어 Python runtime과 native app에서 공통 test vector로 사용한다.

## Verification

- Canonical key order, tamper, wrong session, malformed numeric과 signed 64-bit 범위 테스트
- 실제 localhost UDP에서 100 Hz 100-packet burst, duplicate/reorder와 HMAC rejection 테스트
- Timeout 뒤 인증된 `SESSION_STARTED` reconnect/sequence reset 테스트
- Authenticated feedback endpoint와 tag 검증
- Pairing부터 MuJoCo motion, emergency stop, explicit clear/release와 timeout까지 종단간 테스트
