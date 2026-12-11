# 출처

- 원본: [MuJoCo Menagerie](https://github.com/google-deepmind/mujoco_menagerie) `robotstudio_so101/`
- 커밋: `526cc497b73413ecd990200b926be9357c6e6b26` (2026-12-03)
- 라이선스: Apache-2.0 (`LICENSE`)
- 가져온 파일: `so101.xml`, 이 파일이 참조하는 `assets/*.stl`, `LICENSE`, `README.md`. 파일 내용은 고치지 않았다.

Telephone이 불러올 때 바꾸는 것 (`telephone/robots/so101.py`):

- keyframe과 light를 지운다.
- 팔 관절 5개의 position 서보를 STS3215 정지 토크(2.94 N·m)로 제한한 토크 모터로 바꾼다. 그리퍼는 position 서보 그대로 둔다.
- `gripperframe` 사이트에 툴 바디 `so101_tcp`를 둔다.
