# Galaxy WebXR LeRobot recording smoke test

## 시작

```bash
conda activate telephone
cd /home/home/telephone
telephone webxr --record
```

Terminal의 QR을 Galaxy에서 열고 다음 순서로 진행한다.

1. `Start AR`
2. `Set neutral pose`
3. `Start episode`
4. `Hold to control`을 누른 동안 Franka를 움직인다.
5. Hold를 놓고 phone 자세를 고쳐 잡는다. 이 동안 MuJoCo 물체와 로봇이 움직이지 않아야 한다.
6. 다시 Hold하고 cube를 들어 올린다.
7. `Finish episode`
8. 상태와 success를 확인한 뒤 `Save episode` 또는 `Retry episode`
9. 저장할 episode를 모두 `Save episode`한 뒤 `End session & save`
10. PC terminal에 `Dataset finalized.`가 표시될 때까지 종료하지 않는다.

## 확인 항목

- Hold release 중 viewer camera orbit/pan/zoom은 가능하다.
- Hold release 중 robot/cube physics는 정지한다.
- Hold 중 Gripper 버튼을 누른 직후 Hold를 놓아도 binary open/close operation은 끝까지 완료된다.
- Gripper 버튼만 누르면 arm은 고정되고 gripper motion 동안에만 frame 수가 증가한다.
- Re-clutch 또는 새 gripper-only operation 뒤 `segments`가 증가한다.
- Save 중에는 Review 상태를 유지하고 완료 후 episode 진행 수가 증가한다.
- Retry는 현재 시도만 버리고 같은 episode seed로 재시작한다.
- 버튼을 빠르게 두 번 누르거나 WebXR page를 새로고침해도 episode command가 두 번 실행되지 않는다.
- Camera 경로가 30 Hz를 5 frame 연속 넘기면 현재 episode가 `FAILED`가 되고 render 가속 안내가
  표시된다. 이 경우 해당 dataset을 정상 30 Hz episode로 저장하면 안 된다.

Terminal에 표시된 dataset 경로를 확인한다.

```bash
telephone dev replay DATASET_PATH --episode 0
```

Replay에서 MuJoCo 환경이 열리고 저장된 30 Hz action이 같은 초기 조건에서 재생되어야 한다.

## 중단 복구

- 저장하지 않은 episode 도중 Ctrl+C: 현재 episode는 폐기된다.
- 하나 이상 Save한 뒤 다음 episode 도중 Ctrl+C: 완료 episode는 유지된다.
- 같은 dataset 이름을 덮어쓰지 않는다.
- episode를 하나도 Save하지 않은 session의 빈 dataset directory는 정리된다.
- LeRobot commit 직후 metadata 오류가 있었다면 disk 문제를 해결하고 `Save`를 다시 누른다.
- 프로세스가 그 사이 종료됐다면 `telephone dev recover DATASET_PATH`를 실행한 뒤 replay한다.
- `End session & save`는 저장 완료 episode를 finalize하지만 현재 미저장 episode를 자동 저장하지 않는다.
- Finalize가 실패하면 `Dataset finalized.`가 출력되지 않고 CLI 오류가 표시되어야 한다.
