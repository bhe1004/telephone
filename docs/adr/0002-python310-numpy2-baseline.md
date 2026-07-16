# ADR 0002: Python 3.10 and NumPy 2 Runtime Baseline

- 상태: Accepted for Phase 1
- 날짜: 2026-07-13
- 범위: Python package dependency baseline
- 대체 문서: ADR 0001

## Context

ADR 0001은 LeRobot의 전이 의존성인 Rerun이 NumPy 2를 요구하는 반면 기존 ROS overlay의 Pinocchio가 NumPy 1.x에서만 검증된 문제를 남겼다. Telephone은 Rerun을 직접 사용하지 않지만, 설치 가능한 하나의 Python package를 제공하려면 resolver metadata와 robotics runtime이 함께 만족되는 기준선이 필요하다.

현재 개발 shell은 ROS/ROS2 경로와 user site-package를 포함하므로, 거기서 선택되는 module 경로를 Telephone의 지원 기준으로 간주할 수 없다.

## Verification

격리된 import 경로와 활성 Python 3.10 environment에서 다음 조합을 검증했다.

```text
Python                  3.10.20
LeRobot                 0.4.4
MuJoCo                  3.10.0
Pinocchio (PyPI pin)    4.0.0
NumPy                   2.2.6
opencv-python-headless  4.12.0.88
```

검증 범위:

- MuJoCo import와 기존 Franka model load
- Pinocchio model 생성과 forward kinematics
- LeRobot 0.4.4 image/video dataset write-load round trip
- PyAV video backend
- 격리된 Python 3.10 venv의 Torch 2.9.0 CPU/TorchVision 0.24.0 CPU 조합
- `PYTHONNOUSERSITE=1`, 빈 `PYTHONPATH`에서 전체 install과 `pip check`

## Decision

1. Telephone 0.1 개발 기준은 Python 3.10과 위 package 버전을 `pyproject.toml`에 고정한다.
2. Pinocchio는 PyPI distribution 이름인 `pin==4.0.0`으로 설치한다.
3. NumPy 2.2.6과 호환되는 `opencv-python-headless==4.12.0.88`을 사용한다.
4. Rerun은 LeRobot이 설치하는 전이 의존성으로만 허용하며 Telephone source에서는 import하거나 public 기능으로 노출하지 않는다.
5. LeRobot writer는 이후에도 lazy integration boundary에 두고 `video_backend="pyav"`를 명시한다.
6. `telephone doctor`는 package version과 실제 module origin을 읽기 전용으로 보고하고 ROS/user-site shadowing을 경고한다.
7. `import telephone`은 LeRobot, MuJoCo, Pinocchio, viewer, server 또는 writer를 시작하거나 import하지 않는다.

## Consequences

- ADR 0001의 NumPy 1.x/Rerun metadata 충돌은 해소된다.
- 별도 dataset worker environment는 현재 필요하지 않다.
- ROS overlay가 `pinocchio` import를 가로채는 문제는 dependency conflict가 아니라 launch/import-path 문제로 남는다.
- 현재 개발 environment의 Torch가 user site-package에서 선택되는 상태는 doctor 경고 대상이다. 배포 검증은 새 environment에 dependency가 설치된 조건으로 별도 수행한다.
- root project license는 법적 선택이므로 사용자 결정 전까지 package metadata에 임의로 선언하지 않는다.

## Release gate

- Linux clean environment에서 wheel install과 `pip check` 완료
- `PYTHONNOUSERSITE=1`에서 Telephone CLI 및 LeRobot probe 완료
- 실제 지원 GPU/CUDA 조합은 dataset-only CPU 기준선과 분리해 compatibility table로 관리
