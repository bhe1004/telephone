# ADR 0008: Haptic intensity는 normalized capability hint다

> 상태: Accepted
>
> 기준일: 2026-07-15

## Context

WebXR Vibration API는 시간 pattern만 지원하고 phone motor amplitude를 직접 제어하지 않는다. Android native API는 기기 capability가 있는 경우 amplitude를 제공하며 iOS도 별도 haptic model을 사용한다. Transport별 field를 만들면 같은 MuJoCo contact가 client마다 다른 protocol 의미를 갖게 된다.

## Decision

- `HapticState.intensity`는 finite `[0, 1]` normalized hint다.
- `NONE`은 반드시 `0`, active mode는 `(0, 1]`이다.
- Runtime은 raw contact force를 threshold, clamp, smoothing한 뒤 intensity로 변환한다.
- Intensity는 Newton, motor voltage, acceleration 또는 OS actuator amplitude를 뜻하지 않는다.
- WebXR는 intensity를 bounded duty cycle과 pulse duration으로 근사한다.
- Native Android는 amplitude control capability가 있을 때만 실제 amplitude로 mapping하고, 없으면 timing fallback을 사용한다.
- 모든 client는 intensity와 무관하게 `ttl_ms`, `NONE`, disconnect와 background stop을 우선한다.
- UDP HMAC typed preimage는 `mode` 다음, `ttl_ms` 앞에 float64 intensity를 포함한다.

## Consequences

- Runtime과 유료 native app이 같은 feedback contract를 사용한다.
- WebXR와 native app의 물리적 느낌이 완전히 같다는 보장은 하지 않는다.
- 기기별 calibration은 app-side typed profile로 처리하며 protocol 의미를 변경하지 않는다.
- Protocol v1 fixture와 native app HMAC test vector가 intensity field를 포함한다.
