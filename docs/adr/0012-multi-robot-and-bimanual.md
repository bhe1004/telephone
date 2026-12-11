# ADR 0012: 로봇 추가(UR5e, SO-101)와 폰 두 대로 하는 양팔 조작(OpenArm)

- Status: Accepted
- Date: 2026-12-12

## Context

지원하는 로봇은 Franka FR3 하나였고, 장면 XML이 Franka를 직접 include했다. contracts/v1은 로봇을
`Franka-v0`, action을 `(7,)`, state를 `(22,)`로 고정했다. 제어기, IK, 접촉 감지도 7자유도 팔
하나를 전제로 짜여 있었다. 여기에 일반 6자유도 산업용 팔(UR5e), LeRobot의 기준 저가 팔(SO-101),
양팔 로봇(OpenArm)을 더한다. 계약은 유지하지 않아도 된다는 결정을 받았다.

## Decision

### 장면과 로봇의 분리

- 로봇은 로봇만 담은 `MjSpec`을 만든다(`RobotRegistration.model`). LiftCube는 바닥, 테이블,
  큐브, 카메라를 XML로 만들고, 로봇을 `robot_mount` 프레임에 `attach`한다.
- 월드 좌표계는 로봇 베이스 좌표계다. 테이블 위치, 큐브 생성 범위, 들어 올림 높이, 카메라는
  로봇마다 다른 `LiftCubeLayout`에 둔다 (`envs/task/lift_cube/layout.py`). Franka의 값은 예전
  장면과 같다.
- 물리 옵션(타임스텝 1/600 s 등)은 장면이 정한다. 파지가 필요한 로봇은 `cone=elliptic`,
  `impratio=10`을 요청한다.

### 팔 런타임

- `MujocoArmRuntime`은 `ArmSpec`(관절, 액추에이터, 툴 바디, 손가락 바디, 홈 자세, 토크 한계,
  그리퍼)만으로 팔 하나를 다룬다. Franka, UR5e, SO-101, OpenArm의 각 팔이 모두 이것을 쓴다.
- 서보형(position) 액추에이터를 가진 모델은 불러올 때 토크 모터로 바꾼다. 그리퍼는 모델의
  서보를 그대로 쓰거나(Robotiq, SO-101, OpenArm) Franka처럼 힘 PD로 구동한다.
- 관절 PD 이득은 Franka만 직접 정한다. 나머지는 홈 자세의 관성 행렬에서 대역폭과 감쇠비로
  계산한다. OpenArm 손목은 관절 마찰이 상대적으로 커서 6 Hz를 쓴다.
- 툴 바디는 손가락 패드 사이에 둔다. OpenArm의 upstream 제어점은 손목 중심이라서 손 방향으로
  0.15 m 옮겼다.

### 자유도가 다른 팔의 IK와 임피던스 제어

- 6자유도 이상이면 위치와 자세를 함께 푼다. 자세 유지용 영공간 항은 7자유도 이상에서만 쓴다.
- 5자유도(SO-101)는 모든 자세를 낼 수 없으므로 위치를 먼저 맞추고, 자세는 위치의 영공간에서만
  맞춘다(task priority). 이 영공간은 SVD로 정확하게 구한다. 감쇠된 역행렬로 만든 영공간을 쓰면
  자세 항이 위치를 밀어내서 목표 0.4 mm 앞에서 멈췄다. 위치에 도달하면 수렴으로 본다.
- 임피던스 제어의 감쇠 토크는 명시적으로 적분되므로 `감쇠 × dt`가 관절 관성을 넘으면 발산한다.
  OpenArm 손목(armature 0.002)에서 실제로 발산했다. 관절마다 `D_ii·dt ≤ M_ii`가 되도록 그 관절의
  감쇠만 줄인다. Franka와 UR5e의 관절은 이 한계에 걸리지 않아 동작이 바뀌지 않는다.

### 데이터 계약 (contracts/v1)

- action은 팔마다 7개 값 블록 `[dx, dy, dz, drx, dry, drz, gripper]`을 로봇의 팔 순서대로
  잇는다. 팔이 둘이면 shape `(14,)`, id `telephone.cartesian_corrective.multi_arm.v1`,
  필드 이름 앞에 `left.`/`right.`가 붙는다.
- state는 팔마다 `[q(n), qd(n), ee 위치 3, 쿼터니언 4, 그리퍼 1]` = `2n + 8`개 블록을 잇는다.
- `data_contract.json`에 로봇 표(팔 이름, 팔당 관절 수, action/state shape)를 둔다. 검증기는
  카탈로그의 state shape가 이 표와 맞는지 본다. data sample에는 `robot`이 필수다.

| 로봇 | 팔 | 팔당 관절 | action | state |
|---|---|---|---|---|
| `Franka-v0` | `arm` | 7 | 7 | 22 |
| `UR5e-v0` | `arm` | 6 | 7 | 20 |
| `SO101-v0` | `arm` | 5 | 7 | 18 |
| `OpenArm-v0` | `left`, `right` | 7 | 14 | 44 |

### 양팔: 폰 한 대가 팔 하나

- 팔마다 토큰과 QR이 따로 있다. WebXR 서버는 하나다. 첫 팔의 세션이 서버를 띄우고, 나머지 팔의
  세션은 같은 서버와 이벤트 루프에 붙어서 토큰으로 구분된다. 팔마다 폰은 한 대만 연결된다.
- 팔마다 보통의 `PhoneActionAdapter`가 돌아가므로 클러치, 필터, 속도 제한은 한 팔일 때와 같다.
  `MultiArmActionAdapter`가 두 어댑터를 묶어 러너와 레코더에 하나처럼 보인다.
- 러너는 팔마다 채널(어댑터, 접촉 감지, 햅틱 매퍼, 상태 전송)을 둔다. 햅틱과 조작 상태
  문구는 그 팔의 폰으로만 간다.
- 공유하는 것:
  - **비상정지:** 어느 폰에서 눌러도 두 팔이 모두 멈추고, 해제도 두 팔을 함께 한다.
  - **녹화·설정·카메라 명령:** 어느 폰에서 보내도 로봇 전체에 적용되고, 결과는 두 폰에 모두 간다.
  - **조작 설정:** 로봇 프로필 하나를 두 팔이 같이 쓴다.
- 합친 안전 상태는 가장 심각한 팔의 상태다(E_STOPPED > DISCONNECTED > TIMEOUT > CONTROLLING >
  PAUSED > READY). 그래서 녹화 중 한 폰이 끊기면 녹화가 멈춘다. 텔레옵 모드에서는 연결된
  폰의 팔만 움직이고 다른 팔은 제자리를 지킨다.
- 레코더는 클러치를 하나라도 누르고 있거나, 그리퍼가 하나라도 움직이는 동안을 active time으로
  기록한다.
- 폰 화면은 `session_info.arm`을 받아 "왼팔"/"오른팔"을 시작 화면과 조작 화면 제목에 표시한다.
- CLI: `telephone webxr --robot OpenArm-v0`는 QR 두 개(LEFT, RIGHT)를 띄운다.

## Consequences

- Android 앱은 아직 한 팔만 지원한다. 앱에서 양팔을 쓰려면 팔마다 페어링이 필요하다. 그때는
  WebXR 구현이 기준이다.
- 검증한 것은 시뮬레이션의 스크립트 pick(네 로봇), 정지 유지(네 로봇 × 두 제어기), 두 폰을 흉내 낸 WebXR
  테스트다. 실제 폰 두 대로 OpenArm을 조작해 보는 시험은 아직 하지 않았다.
- SO-101은 자세를 다 낼 수 없어서, 폰을 돌려도 그 회전의 일부만 따라간다
  (`ik_orientation_weight=0.3`).
- OpenArm은 손목 피치가 ±45°라서 테이블을 어깨보다 0.45 m 낮게(0.25 m) 두고 손을 35° 숙인
  자세에서 시작한다.
