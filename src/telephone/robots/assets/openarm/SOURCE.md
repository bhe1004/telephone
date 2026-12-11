# 출처

- 원본: [enactic/openarm_mujoco](https://github.com/enactic/openarm_mujoco) `v2/`
- 커밋: `e7deadedb4efab16f7ae9dae0261bcefc726ae6e` (2026-12-08)
- 라이선스: Apache-2.0 (`LICENSE`)
- 가져온 파일: `pedestal/assembly.xml`, `bimanual/assembly.xml`, `components/*.xml`,
  `components/actuators/effort.xml`, 이 파일들이 참조하는 `assets/` 메시. 상대 경로가 그대로
  맞도록 폴더 구조를 유지했고, 파일 내용은 고치지 않았다.

Telephone이 더한 것:

- `pedestal/openarm_effort.xml`: upstream `pedestal/pedestal_effort.xml`과 같은 조합(페데스털 +
  관절 토크 액추에이터)에서 바닥, 조명, keyframe만 뺀 진입 파일.

Telephone이 불러올 때 바꾸는 것 (`telephone/robots/openarm.py`):

- upstream의 `{left,right}_ee_control_point`는 손목 중심이다. 손가락 패드 사이에 툴 바디
  `openarm_{left,right}_tcp`를 둔다 (손 방향으로 0.15 m).
- 손가락은 upstream position 서보 그대로 쓴다. 오른손은 왼손의 거울상이라 열림 방향이 음수다.
