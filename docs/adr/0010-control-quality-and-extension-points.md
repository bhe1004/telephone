# ADR 0010: 제어 품질 보강과 컨트롤러·설정·플러그인 확장 지점

- Status: Accepted
- Date: 2026-12-11

## Context

30 Hz corrective action은 600 Hz 물리 루프에서 action마다 joint target을 한 번에 바꿨다. 그래서 PD
루프가 20 substep마다 계단 입력을 받았고, IK가 매번 현재 자세에서 출발해 redundant elbow가 해마다
다른 branch로 튈 수 있었다. 폰 pose는 필터 없이 그대로 목표가 되어, 손 떨림과 빠른 손동작이 그대로
로봇 가속도가 됐다. 컨트롤러는 LiftCube에 고정되어 있었고, 조작 감도는 코드 기본값으로만 바꿀 수
있었다. `RobotRuntime`은 MuJoCo `model`/`data`를 요구해서, 실제 로봇 백엔드는 이 인터페이스를
구현할 수 없었다.

## Decision

### 제어 품질 (contracts/v1 변경 없음)

- `CartesianController`는 joint target을 substep마다 선형 보간한다. ramp 속도의 0.8배를
  15 ms low-pass해서 velocity feedforward로 넣는다. IK는 직전 commanded target에서 출발한다.
- IK nullspace에 joint-limit 반발항을 넣는다. 자기충돌하는 해는 거부하고 직전 target을 유지한다.
- step info에 `controller_warning`을 넣는다: `none`, `target_unreachable`, `self_collision`,
  `joint_limit`, `near_singularity`. status schema는 frozen이라 새 필드를 추가하지 않는다. runner가
  경고를 `safety_reason = tracking_<warning>`으로 전달하고, WebXR은 내부 `teleop_status`
  메시지로 힌트를 띄운다.
- `PhoneActionAdapter`는 순서대로 One-Euro filter, backlash deadband, 속도·가속도 setpoint
  limiter(이산 제동 프로파일)를 거친다. limiter가 개입하면 reason은 `tracking_speed_limited`다.

### 컨트롤러 선택

`telephone.control.selection`이 `ik_pd`(기본)와 `cartesian_impedance`를 등록한다. 두
컨트롤러는 같은 7D action을 받고 같은 진단 키를 낸다. `make(controller=...)`는 등록의
`controller_ids`로 검증한다. 선택권이 없는 환경에는 기본값만 허용한다. 선택한 컨트롤러 id와
config를 episode metadata의 `controller`에 기록한다. replay는 이 값을 읽어 같은 컨트롤러로
재생한다. 이 필드가 없는 기존 episode는 `ik_pd`로 재생한다.

### 운영자 설정

`RuntimeConfig.teleop_controller`와 `teleop_motion`을 추가한다. `teleop_motion`은
`PhoneActionConfig`의 필드 중 허용된 것만 override한다. 설정 경로는 config 파일 `teleop` 섹션,
대시보드, `telephone webxr --controller/--motion`이다. 모두 PC-local이며 폰 계약에는 넣지 않는다.
기록 시에는 실제로 쓴 adapter 설정 전체를 episode의 `adapter` metadata에 남긴다.

### 로봇 런타임 분리와 플러그인

`RobotRuntime`에는 상태 읽기, gripper 명령, joint limit만 남긴다. MuJoCo handle, torque
actuation, index는 `MujocoRobotRuntime`으로 옮긴다. 시뮬레이터 컨트롤러와 LiftCube는
`MujocoRobotRuntime`을 요구한다.

entry point group `telephone.robots`와 `telephone.environments`의 `register(registry)`를 built-in
등록 뒤에 호출한다. 실패한 플러그인은 경고를 남기고 건너뛴다. `TELEPHONE_DISABLE_PLUGINS=1`로
플러그인을 끌 수 있다.

## Consequences

- 같은 action 시퀀스라도 이 변경 이전에 기록한 episode를 replay하면 동역학이 약간 다르다.
  보간과 feedforward가 추가됐기 때문이다.
- 기록 주기와 제어 주기의 완전한 분리(S2)는 dataset contract의 frame 주기 정의를 바꿔야 하므로 이번
  범위에서 제외한다. 시뮬레이터 쪽 저수준 제어는 보간으로 이미 600 Hz로 연속이다.
- WebXR의 TCP head-of-line blocking은 브라우저 WebSocket의 한계라서 이 런타임에서는 고칠 수 없다.
  native UDP 앱이 해결 경로다.
