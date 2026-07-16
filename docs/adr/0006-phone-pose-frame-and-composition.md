# ADR 0006: Phone pose frame and clutch-relative composition

- Status: Accepted
- Date: 2026-07-14

## Context

Telephone의 native app과 Galaxy WebXR 검증 페이지가 같은 6DoF pose 의미를 사용해야 한다. ARCore/WebXR pose는 tracked world frame에서 viewer/device pose를 제공한다. 기존 Galaxy 경로는 이 world-frame movement를 robot base movement로 변환했지만 초기 Phase 4 adapter의 기본 matrix와 rotation multiplication order가 그 경로와 달랐다.

## Decision

- App pose는 right-handed tracked world frame의 device pose다.
- Android ARCore/WebXR 축은 `+x=right`, `+y=up`, `-z=forward`로 해석한다.
- Robot base 축은 `+x=forward`, `+y=left`, `+z=up`이다.
- 기본 phone-to-robot rotation은 다음과 같다.

```text
[[ 0,  0, -1],
 [-1,  0,  0],
 [ 0,  1,  0]]
```

- Translation delta는 `p_current - p_reference`인 phone world-frame vector에 위 matrix를 적용한다.
- Rotation delta는 `R_current * R_reference^-1`로 계산하고 similarity transform으로 robot base frame에 옮긴다.
- Robot target rotation은 `R_delta_robot * R_robot_reference`다.
- App은 robot axis mapping이나 per-step delta를 만들지 않고 platform tracking pose를 meter와 normalized XYZW quaternion으로 보낸다.

## Consequences

- Galaxy WebXR와 향후 Android ARCore native app이 동일한 손 움직임 방향을 사용한다.
- iOS native app도 ARKit world-frame pose를 같은 app-side canonical phone frame으로 내보내야 하며, platform-specific display rotation은 app에서 제거한다.
- 좌표축 변경은 runtime typed config로만 수행하고 app UI 설정으로 노출하지 않는다.

## Verification

- Phone `-z` movement가 robot `+x` movement가 되는 실제 MuJoCo end-to-end test
- Non-identity robot reference orientation에서 phone world `+x` rotation이 robot base `+x` rotation error가 되는 unit test
- Galaxy WebXR manual direction checklist
