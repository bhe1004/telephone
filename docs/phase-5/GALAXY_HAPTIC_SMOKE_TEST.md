# Phase 5 Galaxy WebXR Haptic Smoke Test

## 실행

```bash
telephone webxr
```

Galaxy Camera로 새 QR을 열고 다음 순서로 확인한다.

1. AR을 시작하기 전에 `Test vibration`을 누른다.
2. `last vibrate accepted: true`와 120-80-120 ms 패턴의 실제 진동을 확인한다.
3. `Start AR`을 누르고 `Haptics: On`인지 확인한다.
4. 접촉 시 `last feedback`이 `BODY_COLLISION` 또는 `GRASP_HOLD`로 바뀌는지 확인한다.

## 진동이 없을 때 원인 분리

| 화면 결과 | 판정 |
|---|---|
| `API: unavailable` | 현재 브라우저가 Vibration API를 제공하지 않는다. |
| test의 `accepted: false` | 브라우저가 직접 진동 요청을 거절했다. 브라우저/Android 진동 설정과 화면 활성 상태를 확인한다. |
| test의 `accepted: true`, 실제 진동 없음 | 요청은 수락됐지만 기기 설정 또는 브라우저 구현에서 진동이 억제됐다. |
| test는 진동함, `last feedback: NONE` | 브라우저 문제가 아니라 MuJoCo 접촉 판정/threshold 쪽을 확인한다. |
| `last feedback`이 접촉 mode로 바뀌고 `accepted: true` | Telephone 전체 경로는 동작한다. 실제 진동이 없으면 기기 설정/구현 문제다. |

`last feedback`의 괄호 값은 마지막 feedback을 받은 뒤 지난 시간이다. 접촉 직후에도 계속 `NONE`이면 PC dashboard의 `body force`, `grasp force`를 함께 기록한다.

## 판정 항목

```text
Date:
Galaxy model:
Android version:
Chrome version:
BODY_COLLISION pattern while contact persists: PASS/FAIL
Gripper-to-table contact uses BODY_COLLISION: PASS/FAIL
BODY_COLLISION stops after release: PASS/FAIL
GRASP_HOLD repeated short pulse: PASS/FAIL
Finger grasp is not duplicated as body collision: PASS/FAIL
Haptics Off immediately cancels vibration: PASS/FAIL
Background immediately cancels vibration: PASS/FAIL
WebSocket/session stop immediately cancels vibration: PASS/FAIL
TTL loss cancels vibration within 250 ms: PASS/FAIL
Intensity pattern levels perceptibly differ: PASS/FAIL
Pose jitter with haptics enabled:
False positives:
Notes:
```

## 안전 기준

- `BODY_COLLISION`이 `GRASP_HOLD`보다 우선해야 한다.
- 접촉 경계에서 mode가 빠르게 반복 전환되면 실패다.
- 연결이 끊긴 뒤 진동이 남으면 다른 항목과 무관하게 실패다.
- WebXR intensity는 실제 amplitude가 아니라 timing pattern 차이임을 판정 시 구분한다.
