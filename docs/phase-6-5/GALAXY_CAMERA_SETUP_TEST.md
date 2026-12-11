# Galaxy WebXR camera setup 수동 테스트

## 설치 갱신

```bash
conda activate telephone
cd /home/home/telephone
python -m pip install -e .
python -m pip install --force-reinstall --no-deps opencv-python==4.12.0.88
telephone doctor
```

현재 camera GUI는 Qt5 HighGUI가 포함된 `opencv-python 4.12.0.88`을 사용한다. `cv2.getBuildInformation()`의
`GUI` 항목이 `QT5`인지 확인한다. LeRobot의 `opencv-python-headless` 요구사항과 GUI wheel의 package-file
충돌은 아직 release packaging blocker이므로 이 절차는 현재 개발 환경 재현용이다.

## Teleoperation 실행

```bash
telephone webxr
```

LeRobot recording까지 확인하려면 다음을 실행한다.

```bash
telephone webxr --record
```

## Galaxy 조작

1. QR을 스캔해 WebXR page를 연다.
2. 상단이 `PC connected`인지 확인한다.
3. Camera data에서 0~3대를 선택한다.
4. pose를 조정하려면 `Adjust camera pose on this PC`를 선택한다.
5. `Prepare cameras`를 누른다.
6. 조정하지 않는 경우 바로 `Cameras ready`가 표시되는지 확인한다.
7. 조정하는 경우 PC에서 모든 camera를 확정한 뒤 `Cameras ready`인지 확인한다.
8. `Start AR`, `Set neutral pose` 순서로 진행한다.

## PC camera setup 키

```text
W / S          local forward / backward
A / D          local left / right
Q / E          world up / down
Left / Right   yaw
Up / Down      pitch
Z / X          roll
Shift + key    fine adjustment (Telephone Camera Setup window)
Enter          confirm current camera
Backspace      return to previous camera
Esc            cancel setup
```

일반 이동은 키 입력당 5 cm, `Shift` 미세 이동은 1 cm이다. 유효한 키를 처리할 때마다 같은
이벤트 안에서 RGB frame을 다시 렌더링하고 화면을 갱신한다. 창의 `update #N`이 증가하고
`render delta`가 0보다 크면 표시된 camera image도 새 pose를 반영한 것이다.

Camera setup 중 OpenCV `Telephone Camera Setup` window는 현재 선택한 실제 dataset camera와 조작 안내를
표시한다. 별도 MuJoCo viewer는 전체 scene과 red position/forward marker를 표시한다. 키보드 입력은
OpenCV setup window에 focus를 둔 상태에서 수행하고 MuJoCo viewer는 marker 확인용으로 사용한다. 모든
camera를 확정한 뒤에는 MuJoCo viewer와 live camera mosaic가 계속 실행된다.

## 확인 기준

- setup 중 robot/cube physics가 움직이지 않는다.
- marker 위치와 방향이 keyboard 입력에 맞게 움직인다.
- preview 영상이 같은 pose 변경을 즉시 반영한다.
- camera 0대에서는 preview window가 열리지 않는다.
- camera 2대는 좌우, 3대는 2x2 mosaic로 표시된다.
- recording dataset에는 선택한 camera key만 존재한다.
- `meta/telephone_episodes.jsonl`의 `start.cameras`에 확정 pose가 기록된다.
- recording 중 30 Hz overrun 오류가 발생하지 않는다.

현재 제한: camera setup controller가 실행 중일 때 phone의 `End session & save` 요청은 setup이 Enter/Esc로
끝난 뒤 CLI loop에서 처리된다. 이 동작은 후속 lifecycle 수정 전까지 수동 테스트에서 구분해 기록한다.
