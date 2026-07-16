# Phase 1 Completion Report

- 상태: 완료
- 날짜: 2026-07-13
- 범위: 설치 가능한 Python package, CLI와 공통 infrastructure
- 다음 단계: 사용자 승인 후 Phase 2 시작

## 구현 결과

Phase 1의 완료 조건을 만족하는 `telephone` package 기반을 구현했다. 기존 demo runtime은 아직 제거하거나 새 package에 연결하지 않았으며, 이번 단계의 `telephone` 명령은 coordinator와 localhost dashboard만 시작한다. Teleoperation, pairing과 recording capability는 이후 phase가 구현될 때까지 status API에서 명시적으로 `false`다.

구현 범위:

- `pyproject.toml` 기반 `src` layout과 `telephone` console entrypoint
- 가벼운 public import와 package version
- XDG 표준 경로를 따르는 immutable typed config
- 사용자 조치 문구를 포함하는 error hierarchy
- 공통 logging 설정과 current-working-directory 독립적인 resource loader
- 단일 active session을 강제하는 session lifecycle skeleton
- start/stop/context-manager를 갖는 coordinator
- localhost 전용 dashboard, `/healthz`, `/api/status`와 packaged HTML
- 읽기 전용 `telephone doctor` text/JSON report
- unit/integration/protocol test layout
- Python 3.10 + NumPy 2 dependency 결정을 기록한 ADR 0002

## 주요 변경 파일

- `pyproject.toml`, `README.md`
- `src/telephone/config.py`, `errors.py`, `logging_config.py`, `resources.py`
- `src/telephone/cli/`
- `src/telephone/coordinator/`
- `src/telephone/dashboard/`
- `src/telephone/diagnostics/`
- `tests/unit/`, `tests/integration/`, `tests/protocol/`
- `docs/adr/0002-python310-numpy2-baseline.md`
- `IMPLEMENTATION_GUIDE.md`, `IMPLEMENTATION_PLAN.md`

## Dependency baseline

`pyproject.toml`의 첫 개발 기준선:

```text
Python                  3.10.x
LeRobot                 0.4.4
MuJoCo                  3.10.0
Pinocchio (pin)         4.0.0
NumPy                   2.2.6
opencv-python-headless  4.12.0.88
```

PyPI `pin==4.0.0`과 NumPy 2.2.6으로 기존 Franka MJCF model을 생성하고 forward kinematics를 실행했다. Phase 0 LeRobot image/video probe도 같은 NumPy 2 기준선에서 다시 통과했다. Rerun은 LeRobot 전이 의존성으로 설치되지만 Telephone source에서는 사용하거나 import하지 않는다.

## 검증 결과

### Package와 CLI

```bash
python -m pip install -e ".[dev]"
telephone --version
telephone --help
telephone doctor --json
```

- editable install과 console entrypoint 생성 통과
- 다른 working directory인 `/tmp`에서 import, help와 packaged resource load 통과
- `import telephone` 이후 MuJoCo, LeRobot, Pinocchio, Torch import 없음
- import로 생성된 background thread 없음

### Runtime lifecycle

실제 localhost socket을 사용해 다음 두 process를 시작하고 SIGINT를 보냈다.

```text
telephone            -> exit code 0
telephone dashboard  -> exit code 0
```

두 process 모두 dashboard를 시작하고 5초 이내에 thread/socket을 종료했다.

### Automated tests

```bash
python -m ruff check src tests scripts/phase0
python -m ruff format --check src tests scripts/phase0
python -m pytest -q --cov=telephone --cov-report=term-missing
```

결과:

- Ruff check/format 통과
- 21 tests 통과
- Phase 1 package line coverage 82%
- 실제 HTTP `/`, `/healthz`, `/api/status` 검증
- coordinator/dashboard 중복 start/stop 검증
- single-session lifecycle과 invalid transition 검증
- config validation과 read-only doctor 검증
- Phase 0 protocol fixture 11개의 schema/semantic validation을 pytest에서 실행

### Contract와 LeRobot regression

```bash
python scripts/phase0/validate_contracts.py
python scripts/phase0/probe_lerobot_044.py
```

- 11개 valid/invalid protocol fixture와 v1 data contract 통과
- LeRobot 0.4.4 image 및 PyAV video dataset 3-frame round trip 통과
- action `[7]`, state `[22]`, front image와 control timestamp 재확인

### Wheel

```bash
python -m pip wheel --no-deps . --wheel-dir /tmp/telephone-phase1-wheel
```

- `telephone-0.1.0.dev0-py3-none-any.whl` build 통과
- dependency가 없는 임시 venv에 wheel만 설치한 뒤 public import, CLI help와 dashboard HTML resource load 통과

### 자체 검토 수정

초기 Phase 1 자체 검토에서 발견한 항목을 다음과 같이 수정했다.

- coordinator 종료 시 active session을 원자적으로 abort하고 재시작 상태를 `IDLE`로 보장
- 실제 server가 지원하지 않는 IPv6 `::1` 설정 거부
- 11개 protocol fixture의 JSON Schema 및 semantic validation을 pytest에 편입
- timestamp, level, logger, message와 event/component/session/error context를 갖는 JSON logging formatter
- doctor가 일반 파일을 writable directory로 오판하지 않도록 수정
- 위 항목별 회귀 테스트 추가

수정 후 결과:

- 21 tests 통과
- Phase 1 package line coverage 82%
- Ruff check/format 통과

### Clean environment

기존 conda/user-site/ROS package를 사용하지 않는 `/tmp/telephone-phase1-clean` Python 3.10 venv에서 다음을 검증했다.

```text
Torch        2.9.0+cpu
TorchVision  0.24.0+cpu
NumPy        2.2.6
LeRobot      0.4.4
MuJoCo       3.10.0
Pinocchio    4.0.0
```

검증 조건과 결과:

- `PYTHONPATH=` 및 `PYTHONNOUSERSITE=1`
- Telephone 전체 dependency와 wheel 설치 성공
- 모든 주요 module이 venv 내부에서 import됨
- `pip check`: `No broken requirements found`
- `telephone doctor --json`: 모든 항목 PASS
- 설치된 wheel을 대상으로 21 tests 통과
- `telephone`과 `telephone dashboard` 시작 후 SIGINT exit code 0
- CPU Torch 환경에서 LeRobot image/PyAV video round trip 통과

## 남은 위험과 결정

1. 현재 개발 conda environment 자체는 user-site/ROS package가 섞여 있지만 별도의 clean venv 검증은 통과했다. 일반 개발 시 `telephone doctor`가 shadowing을 계속 경고한다.
2. CPU Torch clean baseline은 검증했지만 GPU/CUDA compatibility matrix는 아직 지원 범위가 아니다.
3. shell의 ROS `PYTHONPATH`가 `pinocchio` module을 shadow할 수 있다. doctor는 이를 경고하며 Phase 2 control integration에서는 Telephone launcher/import boundary로 강제한다.
4. root project의 오픈소스 license는 아직 선택되지 않았다. 법적 선택을 임의로 하지 않았으며 공개 배포 전에 MIT 또는 Apache-2.0 등 사용자가 선택한 license를 추가해야 한다.
5. dashboard는 Phase 1 상태 확인 skeleton이다. profile 저장, pairing QR과 zero-setup onboarding은 Phase 7 범위다.

## Review checkpoint

이번 review 대상은 package 구조, bare `telephone`의 범위, XDG config 위치, error/doctor 출력과 localhost dashboard skeleton이다. 승인 후 Phase 1을 `완료`로 바꾸고 Phase 2의 MuJoCo environment/robot core를 시작한다.
