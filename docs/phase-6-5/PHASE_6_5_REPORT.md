# Phase 6.5: Configurable camera setup과 live preview

## 결과

`LiftCube-v0`는 required `state`와 선택 가능한 `front`, `side`, `top` world camera를 제공한다.
Galaxy WebXR test client에서 camera 0~3대와 PC pose adjustment 여부를 선택한 뒤에만 common
`TeleopRunner`와 LeRobot recorder가 시작된다.

Camera setup 중에는 physics가 진행되지 않는다. 하나의 PC window 왼쪽에는 실제 RGB observation,
오른쪽에는 fixed overview와 현재 camera position/forward direction을 나타내는 collision-free red
marker가 표시되고 MuJoCo viewer도 전체 scene 확인용으로 함께 열린다. `Enter`로 한 대씩 확정하며
마지막 camera가 확정된 뒤 같은 viewer에서 teleoperation이 시작된다.

Pygame/OpenGL setup GUI는 CLI main thread에서만 실행한다. WebXR server와 camera configuration
lifecycle은 background thread에 남지만, setup 요청은 main thread로 전달하고 완료를 기다린다.
문자 입력은 Pygame의 `event.unicode`가 아니라 physical key code를 우선 사용하고 setup window의
실제 focus 상태를 title에 표시한다. 취소·종료 시에는 MuJoCo viewer를 Pygame보다 먼저 닫아 GLFW
shutdown 충돌을 피한다.

## GUI backend 결정

LeRobot 0.4.4는 `opencv-python-headless`를 필수 dependency로 선언한다. 일반 `opencv-python`을 함께
설치하면 두 distribution이 같은 `cv2` module을 덮어쓰므로 제품 dependency로 사용할 수 없다.
Telephone은 image array와 LeRobot 경로에서는 headless OpenCV를 유지하고, PC preview window와
keyboard event loop에는 Pygame 2.6.1을 사용한다. 사용자 동작과 표시 결과는 계획한 별도 camera
preview window와 같다.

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

## 남은 수동 검증

- 실제 Galaxy WebXR camera 선택 UI
- setup dual-view Pygame window와 확정 후 MuJoCo viewer 전환
- keyboard pose 조작 감도와 방향
- camera 1/2/3대 live mosaic
- three-camera video recording의 실제 30 Hz 유지 여부
