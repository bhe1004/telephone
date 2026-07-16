# Phase 0 Completion Report

> 상태: Review pending
>
> 완료일: 2026-07-13

## 구현 결과

Phase 0의 계약 고정과 구현 준비를 완료했다. 제품 runtime 코드는 아직 만들지 않았으며, Phase 1에서 사용할 source of truth와 executable probe를 추가했다.

완료한 항목:

- 현재 repository, asset, import와 실행 흐름 inventory
- 재사용/교체/제거 경계와 목표 package structure
- action/state/image data contract v1
- runtime catalog, start session, teleop snapshot와 haptic JSON Schema
- valid/invalid protocol fixture 11개
- native app 전 protocol 검증에 사용할 mock client 정의
- LeRobot 0.4.4 image dataset write/read probe
- LeRobot 0.4.4 AV1 MP4 write/read probe
- timestamp compatibility 정책
- Python/LeRobot/NumPy/Pinocchio/Rerun/Torch dependency ADR

## 고정된 주요 결정

1. action은 `[dx, dy, dz, drx, dry, drz, gripper]` float32 shape `(7,)`다.
2. state는 문서화된 순서의 float32 shape `(22,)`다.
3. default observation은 required `state`와 default `front`다.
4. normalized snapshot과 haptic protocol은 `protocol_version=1`이다.
5. LeRobot 표준 `timestamp`는 `frame_index / fps`를 유지한다.
6. 실제 action-applied monotonic time은 `telephone.control_timestamp_ns` 자동 column에 저장한다.
7. LeRobot 0.4.4 video backend는 현재 검증된 `pyav`를 명시한다.
8. 기존 Franka asset과 검증된 control logic은 새 package로 이식하지만 기존 module boundary는 유지하지 않는다.

## 주요 변경 파일

- `contracts/v1/README.md`
- `contracts/v1/data_contract.json`
- `contracts/v1/schemas/*.schema.json`
- `contracts/v1/fixtures/*.json`
- `scripts/phase0/validate_contracts.py`
- `scripts/phase0/probe_lerobot_044.py`
- `docs/phase-0/REPOSITORY_INVENTORY.md`
- `docs/adr/0001-runtime-dependency-boundary.md`
- `IMPLEMENTATION_GUIDE.md`
- `IMPLEMENTATION_PLAN.md`

## 검증 결과

### Protocol/data contracts

```bash
python scripts/phase0/validate_contracts.py
```

결과:

```text
11 valid/invalid fixtures behaved as expected
v1 data contract validated
```

### LeRobot 0.4.4

```bash
PYTHONPATH= python scripts/phase0/probe_lerobot_044.py
```

결과:

```text
image round trip:  1 episode, 3 frames
state:            float32, shape (22,)
action:           float32, shape (7,)
video round trip: pyav, AV1 MP4, 256x256, 1 episode, 3 frames
control timestamp auxiliary column: preserved
explicit standard timestamp: rejected by LeRobot 0.4.4 validator as expected
```

### MuJoCo asset

```text
nq=9, nv=9, nu=8, ngeom=60
arm joints=7
fingertip center, left finger and right finger bodies found
```

### Syntax

```bash
python -m py_compile \
  scripts/phase0/validate_contracts.py \
  scripts/phase0/probe_lerobot_044.py
```

결과: 통과.

## 발견한 위험과 후속 gate

> Phase 1 갱신: NumPy/Rerun/Pinocchio 항목은 ADR 0002의 NumPy 2.2.6 기준선으로 해결했다. 아래 목록은 Phase 0 종료 시점의 기록으로 보존한다.

- Torch/TorchVision이 현재 user site-package에만 있어 `PYTHONNOUSERSITE=1` dataset probe는 실패한다. Phase 1에서 environment-local dependency로 고정한다.
- Rerun/NumPy dependency metadata 충돌은 release 전에 clean environment에서 해결해야 한다.
- ROS `PYTHONPATH`가 system Pinocchio를 shadow하므로 import path 진단이 필요하다.
- 자동 TorchCodec backend는 현재 binary 조합에서 실패한다. 0.4.4 adapter는 PyAV를 사용한다.
- 16×16 AV1 encoding은 native encoder exception을 일으켰다. writer는 지원 해상도를 validation한 뒤 encoder를 호출한다.
- LeRobot 0.4.4 API는 adapter 한 파일에 격리하고 upgrade 때 probe를 다시 실행한다.

이 항목들은 Phase 0 contract를 불명확하게 만들지는 않으며 각 후속 phase의 명시적 완료 gate로 이동했다.

## 다음 단계

사용자 review 후 Phase 1을 시작한다. Phase 1은 `pyproject.toml`, `src/telephone`, CLI skeleton, config/error/logging 기반과 최소 read-only doctor를 구현한다.
