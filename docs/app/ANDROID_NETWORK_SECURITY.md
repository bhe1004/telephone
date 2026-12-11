# Android Network and Pairing Security

> Telephone Android 앱의 QR, WSS와 credential 구현 규칙
>
> Protocol: Telephone Protocol v1
>
> Updated: 2026-07-16

## 1. 연결 전제

- PC와 Galaxy는 서로 통신 가능한 같은 Wi-Fi 또는 Ethernet LAN에 있어야 한다.
- 앱은 QR의 `wss://HOST:PORT/v1/control`에 직접 연결한다.
- `INTERNET` permission은 필요하지만 cleartext HTTP 허용은 필요하지 않다.
- VPN, guest Wi-Fi client isolation, PC firewall이 연결을 막을 수 있다.
- WSS 연결이 되더라도 `native_session_started.transport`의 UDP host/port에도 접근 가능해야 한다.

## 2. app-only QR intent

Android manifest에는 `telephone://pair`만 처리하는 deep-link intent filter를 둔다.

```xml
<intent-filter>
    <action android:name="android.intent.action.VIEW" />
    <category android:name="android.intent.category.DEFAULT" />
    <category android:name="android.intent.category.BROWSABLE" />
    <data android:scheme="telephone" android:host="pair" />
</intent-filter>
```

수신 Activity는 URI를 UI state에 직접 보관하지 말고 즉시 parser에 넘긴다. Parser는 field 누락, 중복,
unknown field, protocol version, expiry, endpoint scheme/path와 fingerprint 형식을 모두 검사한다. 앱이 설치되지
않았을 때 browser fallback URL은 없다. WebXR 테스트는 PC에서 `telephone webxr`로 별도 실행한다.

## 3. TLS pinning

Runtime은 실행마다 새 self-signed ECDSA P-256 certificate를 만든다. 따라서 Android의 고정
`network_security_config` 또는 APK에 넣은 고정 pin으로는 연결할 수 없다. 현재 QR에서 읽은 leaf certificate
DER SHA-256 fingerprint를 그 연결에만 사용한다.

필수 검증 순서:

1. WSS TLS handshake에서 peer leaf certificate를 가져온다.
2. certificate validity 기간을 검사한다.
3. leaf certificate의 DER bytes에 SHA-256을 계산한다.
4. QR `certificate_sha256` 32 bytes와 constant-time 비교한다.
5. endpoint host와 certificate SAN의 DNS/IP 일치를 검사한다.
6. 모두 성공한 뒤에만 `native_pairing_request`와 secret을 보낸다.

금지 사항:

- 모든 self-signed certificate를 허용하는 trust manager
- 항상 `true`를 반환하는 hostname verifier
- pin mismatch 뒤 사용자 확인만 받고 계속 연결
- QR secret 또는 credential을 WSS URL/query/header에 넣기
- process 전역 TLS 설정을 바꿔 다른 HTTPS 연결에도 같은 trust 정책을 적용하기

OkHttp를 사용한다면 QR별 전용 client를 만들고, exact leaf pin을 검사하는 `X509TrustManager`와 기본 hostname
검증을 함께 적용한다. 일반적인 `CertificatePinner`만 추가하면 self-signed chain 신뢰 단계에서 먼저 실패할 수
있으므로, 동적 leaf pin을 신뢰 기준으로 삼는 전용 socket factory가 필요하다. 연결 종료 뒤 이 client와 pin을
폐기한다.

## 4. secret과 credential 저장

| 값 | 수명 | 저장 위치 |
|---|---|---|
| QR pairing secret | pairing 성공 전까지 | process memory only |
| certificate pin | 해당 runtime 연결 동안 | process memory 또는 credential과 함께 암호화 저장 |
| `client_id` | 앱 설치 수명 | 앱 private storage; 128-bit 이상 random ID |
| pairing credential | server expiry까지 | Android Keystore-backed encryption 또는 process memory |
| UDP session key | session 동안 | process memory only |

Pairing 성공 즉시 QR secret과 원본 URI string을 지운다. 로그, crash report, analytics, screenshot state,
SavedStateHandle과 clipboard에 secret/credential을 남기지 않는다. Reconnect는 JSON body의
`native_authentication_request`만 사용하며, 저장된 `client_id`가 credential 소유자와 같아야 한다.

## 5. 연결 상태와 재접속

- 한 runtime에는 native WSS client 하나만 연결할 수 있다.
- 처음 5초 안에 pairing 또는 authentication message를 보내야 한다.
- 인증 실패, pin mismatch, protocol mismatch는 현재 socket을 닫고 control UI를 비활성화한다.
- reconnect 성공 뒤 첫 `native_app_status`를 받을 때까지 Hold, record와 camera command를 막는다.
- credential expiry는 재-pairing이 필요하며 기존 UDP key를 즉시 폐기한다.
- WSS disconnect 때 clutch를 local false로 만들고 모든 vibration을 즉시 중지한다.

## 6. Android 테스트 항목

- 올바른 pin은 연결되고 한 bit 다른 pin은 handshake 전에 실패한다.
- QR secret은 성공 후 재사용할 수 없다.
- 같은 credential과 다른 `client_id` 조합은 거부된다.
- URL query에 credential을 넣은 연결은 HTTP 400으로 거부된다.
- browser Origin이 있는 WebSocket은 HTTP 403으로 거부된다.
- 두 번째 동시 client는 HTTP 409로 거부된다.
- credential, secret과 dataset path가 app log 및 PC status 응답에 없다.
- app background, screen lock, Wi-Fi 전환과 runtime 종료 시 socket/AR/haptic 자원이 닫힌다.
