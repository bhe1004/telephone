# Phase 6.5: Configurable camera setup과 live preview

## 결과

`LiftCube-v0`는 required `state`와 선택 가능한 `front`, `side`, `top` world camera를 제공한다.
Galaxy WebXR test client에서 camera 0~3대와 PC pose adjustment 여부를 선택한 뒤에만 common
`TeleopRunner`와 LeRobot recorder가 시작된다.

Camera setup 중에는 physics가 진행되지 않는다. OpenCV `Telephone Camera Setup` window에는 현재
camera의 실제 RGB observation과 키 안내를 표시한다. 별도 MuJoCo viewer에는 전체 scene과 현재 camera
position/forward direction을 나타내는 collision-free red marker를 표시한다. `Enter`로 한 대씩 확정하며
마지막 camera가 확정된 뒤 같은 MuJoCo viewer에서 teleoperation이 시작된다.

OpenCV HighGUI와 MuJoCo/GLFW GUI는 CLI main thread에서 실행한다. WebXR server와 camera configuration
lifecycle은 background thread에 남지만, setup 요청은 main thread로 전달하고 완료를 기다린다. 키 입력은
OpenCV `waitKeyEx`의 ASCII/X11/Win32 code를 backend-independent camera command로 정규화한다. 유효한 pose
변경을 처리한 같은 event에서 RGB frame과 MuJoCo marker를 동기적으로 다시 렌더링한다.

## GUI backend 결정

Pygame/SDL window는 MuJoCo GLFW context와 같은 process에서 frame 갱신이 멈추는 문제가 확인되어 현재
기본 backend에서 제외했다. 현재 실행 경로는 Qt5 HighGUI가 활성화된 `opencv-python==4.12.0.88`의
`cv2.imshow`/`waitKeyEx`를 사용한다. `PygameCameraWindow`는 fallback과 회귀 테스트용으로만 남아 있다.

LeRobot 0.4.4는 `opencv-python-headless`를 필수 dependency로 선언하고 두 OpenCV distribution은 같은
`cv2` 파일을 소유한다. 따라서 GUI wheel을 마지막에 설치하는 현재 개발 환경은 동작하지만 clean
`pip check`를 만족하는 release 구성은 아니다. 이 dependency 경계는 Phase 9 release hardening의
미해결 blocker로 유지한다.

## 고정 계약

- camera IDs: `front`, `side`, `top`
- maximum selected cameras: 3
- image: RGB HWC `uint8`, 256x256
- camera pose: world position + XYZW quaternion
- MuJoCo camera forward axis: local `-Z`
- setup translation: camera-local forward/left/right, world up/down
- setup rotation: local pitch/yaw/roll
- selected image frame은 preview와 dataset writer가 공유
- camera pose는 episode 도중 변경 불가

## WebXR UI

- 상시 상태는 `PC connected`/`Not connected` badge만 표시
- `Test vibration`과 haptic diagnostic panel 제거
- camera count 0/1/2/3 선택
- PC camera adjustment checkbox
- camera setup 완료 전 `Start AR` 비활성화
- critical configuration error만 일시적인 alert로 표시
- session 종료와 저장된 dataset finalize를 요청하는 `End session & save`

현재 WebXR test adapter는 session environment를 먼저 `state` only로 만들고 authenticated browser의
camera configuration을 기다린다. 이 임시 message는 native app의 최종 control plane이 아니며 Phase 7에서
정식 `START_SESSION` network endpoint에 통합한다.

## Dataset

사용자가 선택한 camera만 LeRobot feature에 포함한다.

```text
observation.images.front
observation.images.side
observation.images.top
```

각 Telephone episode metadata에는 다음 snapshot이 저장된다.

- camera ID와 observation key
- width/height/layout/color
- world position
- world XYZW quaternion
- world-from-camera rotation matrix
- vertical FOV
- pixel intrinsics `fx`, `fy`, `cx`, `cy`

Camera 0대를 선택하면 dataset에는 `observation.state`만 있고 camera metadata는 빈 목록이다.

## 자동 검증

- camera request 0~3대 validation
- camera observation catalog와 Teleop observation 선택
- physics time을 증가시키지 않는 sequential setup
- camera pose set/get과 marker lifecycle
- 1/2/3-camera preview mosaic
- WebXR config 제출 후 runner delayed start
- LeRobot three-camera feature/metadata round trip
- protocol fixture validation
- Ruff lint
- 현재 전체 regression 128 tests, line coverage 83%

## 남은 수동 검증

- 실제 Galaxy WebXR camera 선택 UI
- OpenCV selected-camera frame과 MuJoCo red marker의 동시 갱신
- keyboard pose 조작 감도와 방향
- camera 1/2/3대 live mosaic
- three-camera video recording의 실제 30 Hz 유지 여부

## 현재 제한

- camera setup 도중 phone에서 종료를 요청하면 Enter/Esc로 setup loop를 끝낸 뒤 CLI가 요청을 처리한다.
