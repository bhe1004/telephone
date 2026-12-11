# 출처

- 원본: [MuJoCo Menagerie](https://github.com/google-deepmind/mujoco_menagerie) `universal_robots_ur5e/`
- 커밋: `526cc497b73413ecd990200b926be9357c6e6b26` (2026-12-03)
- 라이선스: BSD-3-Clause (`LICENSE`)
- 가져온 파일: `ur5e.xml`, 이 파일이 참조하는 `assets/*.obj`, `LICENSE`, `README.md`. 파일 내용은 고치지 않았다.

Telephone이 불러올 때 바꾸는 것 (`telephone/robots/ur5e.py`):

- keyframe과 light를 지운다. 장면(scene)이 따로 둔다.
- 관절 position 액추에이터를 UR5e 정격 토크(150/150/150/28/28/28 N·m)로 제한한 토크 모터로 바꾼다.
- `attachment_site`에 Robotiq 2F-85를 `robotiq_` 접두사로 붙이고, `robotiq_pinch` 위치에 툴 바디 `ur5e_tcp`를 둔다.
