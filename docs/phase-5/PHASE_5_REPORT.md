# Phase 5 구현 보고서

> 상태: 자동 구현 및 검증 완료, Galaxy 실기기 haptic review 대기
>
> 기준일: 2026-07-15

## 구현 결과

- MuJoCo의 모든 physics substep에서 `mj_contactForce`를 읽고 control step peak force로 집계한다.
- Franka collision geom을 body, left finger, right finger로 분리하고 `LiftCube-v0` cube를 graspable body로 등록했다.
- 팔/hand/finger의 모든 외부 접촉과 MuJoCo가 생성한 robot self-contact를 일반 collision으로 수집한다.
- cube finger contact는 안정적인 bilateral closing grasp로 확정되기 전까지 일반 collision이며, 확정된 grasp만 별도 pulse로 전환한다.
- 일반 collision과 양쪽 finger의 동일 물체 grasp에 threshold, hysteresis와 debounce를 적용했다.
- `BODY_COLLISION > GRASP_HOLD > NONE` state와 normalized `intensity`를 생성한다.
- mode transition/intensity 변화/100 ms heartbeat만 전송하고 feedback TTL은 기본 250 ms다.
- WebXR는 intensity를 duty cycle과 pulse duration으로 근사하며 `NONE`, TTL, background, tracking loss, page hide와 disconnect에서 vibration을 취소한다.
- Dashboard status와 WebXR diagnostic에 mode, intensity와 contact force를 표시한다.
- Coordinator가 haptic capability를 광고하고 `telephone webxr`가 haptics를 활성화한다.

## Protocol 변경

- `HapticState.intensity`: finite normalized `[0, 1]`
- `NONE`: `intensity=0`
- active mode: `intensity>0`
- UDP HMAC typed preimage에 float64 intensity 추가
- Android native amplitude와 WebXR timing fallback의 공통 의미는 ADR 0008에 정의

## 자동 검증

```text
Ruff format/check: PASS
Protocol fixtures: 26 PASS
Pytest: 95 PASS
Coverage: 86%
telephone webxr --no-tunnel startup/cleanup: PASS
Runtime WebXR haptic catalog: NONE, BODY_COLLISION, GRASP_HOLD
```

테스트는 실제 `mj_contactForce` body/bilateral finger force, gripper-table contact, Franka self-collision, 빈 gripper close 오탐 방지, geom group 분리, debounce/hysteresis, grasp 조건, collision 우선순위, intensity/heartbeat, runner final `NONE`, UDP HMAC과 WebXR end-to-end feedback을 포함한다.

## 직접 검토할 항목

Galaxy에서 `docs/phase-5/GALAXY_HAPTIC_SMOKE_TEST.md`를 실행한다.

- arm/gripper/table/self-collision pattern의 지속성과 false positive
- cube grasp pulse와 release
- intensity timing 단계의 체감 차이
- background/disconnect/TTL stop
- vibration이 WebXR pose tracking에 주는 jitter

실기기 결과에 따라 force threshold, saturation과 WebXR timing만 조정한다. mode, TTL과 normalized intensity protocol 의미는 변경하지 않는다.
