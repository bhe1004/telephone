# ADR 0001: Runtime Dependency Boundary

- 상태: Superseded by ADR 0002
- 날짜: 2026-07-13
- 범위: Python 3.10, LeRobot 0.4.4, MuJoCo, Pinocchio, Rerun

> 이 문서는 Phase 0 당시의 위험 평가를 보존한다. Phase 1에서 NumPy 2 기준선 검증을 완료했으며 현재 결정은 `0002-python310-numpy2-baseline.md`를 따른다.

## Context

Telephone 첫 구현은 기존 Python 3.10 environment를 유지하며 LeRobot dataset을 표준 기록 형식으로 사용한다. 현재 검증된 package 조합은 다음과 같다.

```text
Python                  3.10.20
LeRobot                 0.4.4
MuJoCo                  3.10.0
Pinocchio               4.0.0
NumPy                   1.26.4
opencv-python-headless  4.11.0.86
Rerun SDK               0.26.2
```

세 문제가 있다.

1. shell의 ROS/ROS2 overlay가 conda Pinocchio보다 먼저 선택될 수 있다.
2. `rerun-sdk==0.26.2` metadata는 NumPy 2를 요구하지만 현재 전체 robotics stack은 NumPy 1.26.4에서만 함께 검증됐다.
3. Torch와 TorchVision은 현재 conda environment가 아니라 user site-package에서만 제공된다.

Telephone은 Rerun viewer를 제품 core나 recording path에서 사용하지 않는다. LeRobot import가 단순 environment 사용까지 깨뜨려서도 안 된다.

## Decision

1. 첫 development baseline은 위 버전을 고정한다.
2. LeRobot API 호출은 `telephone.datasets.lerobot_writer` 경계 안으로 한정하고 lazy import한다.
3. Pinocchio import는 `telephone.control` 경계 안으로 한정하고 ROS shadowing을 진단한다.
4. core package import, catalog 조회와 `telephone doctor`의 기본 검사는 LeRobot writer나 Pinocchio model 생성을 요구하지 않는다.
5. Rerun을 Telephone code에서 import하거나 public 기능으로 사용하지 않는다.
6. Phase 1 lock/constraint에는 NumPy와 OpenCV compatibility pin을 명시한다.
7. package install이 사용자 system Python이나 ROS environment를 자동 수정하지 않는다.
8. release dependency 조합은 clean environment에서 `pip check`까지 통과해야 한다. 현재 environment의 Rerun/NumPy metadata 충돌은 release 완료 상태로 간주하지 않는다.
9. Phase 1부터 CI와 release probe는 `PYTHONNOUSERSITE=1`에서 실행하며 Torch를 environment dependency로 설치한다.
10. LeRobot 0.4.4 video create/load에는 `video_backend="pyav"`를 명시한다. 현재 자동 선택되는 TorchCodec backend는 지원 조합으로 간주하지 않는다.

## Release gate

Phase 8 이전에 다음 중 하나를 선택하고 clean-install CI로 검증한다.

### Option A: NumPy 2 compatible robotics stack

MuJoCo와 conda/PyPI Pinocchio를 NumPy 2 조합으로 새 clean environment에서 검증한다. 성공하면 LeRobot/Rerun metadata와 일치하는 단일 process 구성을 사용한다.

### Option B: Dataset worker isolation

runtime control process는 검증된 robotics dependency를 유지하고 LeRobot writer는 별도 process/environment boundary로 격리한다. 이 선택은 IPC, lifecycle, failure recovery와 packaging 복잡도를 감수할 가치가 있을 때만 사용한다.

### Option C: Supported LeRobot compatibility patch

LeRobot upstream이 dataset-only dependency 또는 NumPy 1.x compatible visualization dependency를 제공하면 공식 release로 전환한다. 임의 fork는 마지막 선택지다.

## Rejected for now

- Pinocchio 검증 없이 NumPy 2를 강제한다.
- `pip check` 충돌을 숨긴 채 release한다.
- Telephone core module에서 LeRobot이나 Rerun을 eager import한다.
- ROS `PYTHONPATH`를 사용자의 shell에서 영구 삭제한다.
- 사용자에게 두 개의 terminal이나 수동 writer process 실행을 요구한다.

## Consequences

- Phase 0/6 dataset probe는 cache와 dataset root를 명시해 재현한다.
- `telephone doctor`는 실제 module 경로를 함께 보고해 ROS shadowing을 발견한다.
- 개발 중에는 Rerun visualization을 지원 범위로 보지 않는다.
- 최종 packaging 결정이 내려질 때 이 ADR을 supersede하는 새 ADR을 작성한다.
