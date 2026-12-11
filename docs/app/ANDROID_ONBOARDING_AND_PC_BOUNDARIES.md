# Android Onboarding and PC Ownership Boundaries

이 문서는 Telephone Android 앱의 첫 연결 화면과 PC 설정의 책임 경계를 정의한다. 앱 개발자는 이 문서와
`NATIVE_PROTOCOL_FLOW.md`만으로 QR onboarding과 catalog UI를 구현할 수 있다.

## 1. Normal user flow

PC 사용자의 정상 경로는 다음뿐이다.

```text
Ubuntu terminal: telephone
  -> localhost dashboard starts
  -> native WSS/UDP runtime starts
  -> terminal prints telephone://pair QR
  -> Galaxy app scans QR
  -> pinned WSS pair -> catalog -> Teleop or Record
```

`telephone doctor`는 문제 해결용이고 정상 onboarding의 선행 단계가 아니다. `telephone webxr`는 임시
browser 검증 경로이며 Native 앱 onboarding에 사용하지 않는다.

## 2. Android deep link

앱 manifest는 scheme `telephone`, host `pair`를 처리하는 intent filter를 둔다. QR 전체 형식과 query
field는 `native_pairing_qr.schema.json`과 `NativePairingQr.from_uri`가 기준이다.

- 일반 `telephone` QR에는 HTTPS/WebXR fallback URL이 없다.
- QR을 외부 browser WebSocket 주소로 변환하지 않는다.
- 앱이 설치되지 않은 phone에서는 QR을 처리할 앱이 없을 수 있다. browser로 자동 fallback하지 않는다.
- 앱은 QR certificate SHA-256 pin을 검증한 뒤에만 one-time secret을 전송한다.
- secret이 소비되거나 QR이 만료되면 PC의 새 QR을 다시 스캔한다.

## 3. What the app receives

Pinned WSS를 통해 앱에 전달되는 설정은 다음뿐이다.

- protocol/session config version
- environment/robot ID와 표시 label
- compatible pair
- observation ID와 shape/dtype/required/default
- dataset profile ID
- Teleop/Record/haptic capability
- session별 UDP host, port, timeout/rate
- authoritative runtime status와 command ack

Dataset profile은 `default`, `lab-a` 같은 opaque ID다. 앱은 profile ID가 실제 어느 directory인지 알지
못하며 알아서도 안 된다.

## 4. PC-only settings

다음 값은 localhost dashboard와 versioned PC config만 소유한다.

- dataset profile ID → absolute/local dataset root
- native advertised LAN host override
- UDP/WSS/dashboard bind port
- controller, workspace, torque/contact/haptic threshold
- Hugging Face credential
- future custom environment/robot plugin path와 admin credential

앱 request에는 filesystem path, `HF_TOKEN`, dashboard CSRF token 또는 admin secret field가 없다. 서버도
catalog/status/error에 이 값을 넣지 않는다.

## 5. PC config and migration

새 config 위치는 XDG 기본값 `${XDG_CONFIG_HOME:-~/.config}/telephone/config.json`이고
`config_version: 1`을 사용한다.

```json
{
  "config_version": 1,
  "native_control": {
    "bind_host": "0.0.0.0",
    "bind_port": 0,
    "advertised_host": null
  },
  "dataset_profiles": {
    "default": {"dataset_root": "/home/user/telephone-datasets"},
    "lab-a": {"dataset_root": "/mnt/lab-a/telephone"}
  }
}
```

Version 없는 legacy top-level `dataset_root`는 읽을 수 있다. Dashboard에서 다음에 저장할 때 v1의
`dataset_profiles.default`로 migration되고 config file은 mode `0600`으로 atomic replace된다. 미래
version을 현재 runtime이 추측해 읽지 않으며 session 시작 전에 명확히 거부한다.

## 6. Localhost dashboard

Dashboard는 항상 `127.0.0.1`/`localhost`에만 bind한다. `/api/settings`는 PC path를 표시하므로 native
WSS나 LAN에 proxy하면 안 된다.

설정 저장은 다음 방어를 갖는다.

- page별 random CSRF token
- `X-Telephone-CSRF` header
- `Content-Type: application/json`
- 64 KiB request limit
- strict field validation
- credentials 값 비직렬화

LAN host나 default dataset root를 저장하면 현재 process에 부분 적용하지 않고 `restart_required=true`를
표시한다. PC 사용자가 Telephone을 재시작한 뒤 새 QR을 사용한다.

## 7. Hugging Face boundary

현재 recording은 PC-local LeRobot dataset 저장까지가 기본이다. 미래 upload가 credential을 필요로 할
때도 token은 PC의 `HF_TOKEN` 환경변수나 OS secret store만 사용한다.

- Dashboard는 `credential_configured=true/false`와 source label만 표시한다.
- `telephone doctor`도 token 존재 여부만 보고한다.
- Android 앱은 token 입력, 저장, refresh 또는 전송을 구현하지 않는다.
- app log/support report/native status에 token 값이 들어가면 보안 오류다.

## 8. Network troubleshooting

기본 advertised host는 PC default route의 phone-accessible IPv4를 자동 선택한다. QR의 host로 phone이
접속하지 못하면 같은 Wi-Fi/LAN인지 확인하고 dashboard에서 PC의 Wi-Fi/Ethernet IPv4를 명시한 뒤
Telephone을 재시작한다.

`telephone doctor --json`의 중요 항목:

- `native-lan-address`
- `dashboard-bind`
- `path:dataset`
- `camera-preview-display`
- `binary-stack-origin`
- `huggingface-credential`

Support report에는 secret 값이 포함되지 않는다. 단, PC-local path와 LAN 주소는 진단 정보이므로 공개
issue에 올리기 전에 사용자가 검토해야 한다.

## 9. Android acceptance checklist

- `telephone://pair`만 app onboarding으로 처리한다.
- pin 검증 전 secret을 전송하지 않는다.
- catalog의 dataset profile ID만 저장/선택한다.
- app model에 dataset root/path field를 만들지 않는다.
- dashboard URL/API를 Android 앱에서 호출하지 않는다.
- LAN host가 바뀌면 기존 QR/credential endpoint를 임의 수정하지 않고 새 QR을 스캔한다.
- reconnect credential은 Android Keystore-backed storage를 사용한다.
- Android logs/analytics/crash reports에서 QR secret, credential과 endpoint query를 제거한다.

Camera와 Record 구현은 `ANDROID_CAMERA_AND_RECORDING.md`, UDP/ARCore 구현은
`ANDROID_TELEOP_IMPLEMENTATION.md`를 따른다.
