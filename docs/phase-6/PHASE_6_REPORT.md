# Phase 6: LeRobot recording과 replay

> 상태: 구현 완료, Galaxy WebXR 수동 review 대기

## 결과

Telephone Record mode가 `LiftCube-v0 + Franka-v0`의 `observation.state`, 고정 `front` RGB video와
실제 적용된 7D action을 LeRobot 0.4.4 dataset으로 저장한다. Dataset, environment action과 replay는
30 Hz이며 MuJoCo는 600 Hz physics에서 action당 20 substep을 수행한다. Phone/WebXR pose 수신률은
기존 50/60 Hz latest-value 경로를 유지한다.

## Active-time 규칙

- Hold 또는 의도적인 gripper motion 동안만 physics와 frame이 함께 진행된다.
- Hold release 동안 physics, frame index와 `frame_index / 30` timestamp가 정지한다.
- Viewer camera는 계속 움직일 수 있다.
- Pause 중 physical state가 외부에서 바뀌면 현재 episode를 저장하지 않는다.
- Gripper command는 binary `0=open`, `1=closed` operation이며 Hold 중 시작해도 Hold 해제 뒤
  target/contact stall까지 완결된다.
- E-stop, timeout, tracking loss와 disconnect에서는 진행 중인 gripper operation도 즉시 취소한다.
- 새 contiguous clutch/gripper active-time 구간마다 `telephone.segment_index`를 증가시킨다.
- Gripper-only frame은 arm action을 zero로 저장한다.
- 성공 감지는 자동 저장하지 않고 Review에서 사용자가 Save/Retry를 선택한다.

## Dataset

기본 feature:

- `observation.state`: float32 `(22,)`
- `observation.images.front`: 256x256 RGB, PyAV video
- `action`: float32 `(7,)`
- `timestamp`: LeRobot 자동 `frame_index / 30`
- `telephone.control_timestamp_ns`
- `telephone.segment_index`
- `next.reward`, `next.done`, `telephone.success`

`meta/telephone.json`에는 Telephone/LeRobot version, git revision, environment, robot, observation,
30/600 Hz 시간축과 session 정보를 저장한다. `meta/telephone_episodes.jsonl`에는 seed, initial state,
camera extrinsics/intrinsics, final observation state, task result와 termination reason을 저장한다.

Writer는 recording 중 disk reserve를 다시 확인하고 pending journal을 사용한다. LeRobot episode commit
뒤 Telephone metadata 쓰기가 실패하면 Save를 재시도할 수 있고, 프로세스가 중단된 경우
`telephone dev recover DATASET_PATH`로 복구한다. Recording/write 오류는 episode만 FAILED 처리하며
runner와 WebXR 상태 통신은 유지한다.

Session 종료 시에는 이미 `Save episode`를 마친 episode만 보존하고 현재 ARMED/CAPTURING/PAUSED/REVIEW
episode는 abort한 뒤 dataset을 finalize한다. Phone의 `End session & save`와 Ctrl+C는 같은 cleanup 경로를
사용한다. Recorder finalize나 environment resource cleanup이 실패하면 worker 오류를 `runner.stop()`에서
다시 올려 coordinator와 CLI까지 전파하므로 `Dataset finalized.` 성공 문구를 출력하지 않는다.

WebXR episode command는 persistent client ID, sequence와 execution ack를 사용한다. Ack 유실 시 같은
sequence를 재전송하므로 page refresh나 double tap이 episode operation을 중복 실행하지 않는다.

Camera/state/write path가 30 Hz budget을 5 frame 연속 초과하면 현재 episode를 FAILED 처리한다. 따라서
느린 software rendering 결과를 30 Hz dataset으로 조용히 저장하지 않는다.

## 실행

```bash
telephone webxr --record
```

Terminal에 QR과 dataset 경로가 표시된다. WebXR 화면에서 `Start episode`, 조작, `Finish episode`,
`Save episode` 순서로 저장한다. 현재 WebXR 검증 기본값은 20 episodes이며 정식 앱에서는 session
설정 화면의 episode 수를 사용한다.

종료 전 현재 episode를 보존하려면 반드시 `Finish episode`와 `Save episode`를 먼저 완료한다. 그 뒤
`End session & save`를 누르면 PC가 LeRobot dataset을 finalize하고 성공한 경우에만 terminal에
`Dataset finalized.`를 표시한다.

Replay:

```bash
telephone dev replay DATASET_PATH --episode 0
```

## 검증

```bash
env -u PYTHONPATH -u LD_LIBRARY_PATH python -m pytest --cov=telephone --cov-report=term-missing -q
ruff check src tests
env -u PYTHONPATH -u LD_LIBRARY_PATH python scripts/phase0/validate_contracts.py
```

결과:

- 128 tests passed
- total coverage 83%
- 26 protocol fixtures와 data contract 통과
- 실제 `LiftCube state + front video + action` 생성/LeRobot reload 통과
- WebXR recording command부터 video episode commit까지 종단간 통과
- 저장 action replay 통과
- replay가 recorded `observation.state`와 비교한 RMSE/max-absolute error를 보고
- replay가 마지막 action 뒤 final observation까지 비교
- binary gripper completion/unsafe cancellation, writer failure isolation, sustained-overrun abort 검증
- pending metadata retry/recovery와 WebXR command deduplication 검증
- dataset finalize 실패의 runner/coordinator/CLI 오류 전파 회귀 검증

LeRobot 0.4.4/Hugging Face scalar conversion과 TorchVision video deprecation warning은 확인된 upstream
warning이다. Feature metadata/dtype와 reload 값은 integration test에서 별도로 검증한다.
