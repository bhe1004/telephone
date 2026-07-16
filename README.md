# Telephone

Telephone is an open-source PC runtime for smartphone-driven robot teleoperation and LeRobot data collection.

The project is currently under active development. The first supported simulation combination is the MuJoCo `LiftCube-v0` environment with the `Franka-v0` robot. The public runtime starts with one command:

```bash
telephone
```

Project decisions and implementation status are documented in:

- [`IMPLEMENTATION_GUIDE.md`](IMPLEMENTATION_GUIDE.md)
- [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md)

Developer installation:

```bash
python -m pip install -e ".[dev]"
# The PC camera preview uses cv2.imshow, so the GUI OpenCV wheel is required.
# lerobot pins opencv-python-headless (GUI: NONE); if a reinstall pulls it back
# in, the camera window stops refreshing — restore the GUI build with:
python -m pip install --force-reinstall opencv-python
telephone doctor
```

The minimal environment API for external policies is available independently of the phone transport:

```python
from telephone.environment import make

env = make(
    environment="LiftCube-v0",
    robot="Franka-v0",
    observations=["state", "front"],
    render_mode="rgb_array",
)
observation, info = env.reset(seed=0)
observation, reward, terminated, truncated, info = env.step(env.zero_action())
env.close()
```

Phase 4 adds the authenticated native-app UDP data plane, clutch-relative phone pose mapping, a paced MuJoCo teleoperation runner, timeout/e-stop safety, and a Galaxy QR/WebXR adapter that drives the same Coordinator-owned `LiftCube-v0` environment. Phase 5 adds MuJoCo body/grasp contact detection, normalized haptic intensity, bounded feedback heartbeat/TTL and WebXR vibration patterns. Phase 6 adds 30 Hz active-time LeRobot state/image/action recording, episode review/retry, interruption-safe commit and recorded-action replay. Phase 6.5 adds optional `front`/`side`/`top` camera observations, sequential PC pose adjustment, live preview and per-episode camera calibration metadata.

Galaxy WebXR recording test:

```bash
telephone webxr --record
```

Replay a saved episode:

```bash
telephone dev replay DATASET_PATH --episode 0
```

Recover Telephone metadata if a process stopped after LeRobot committed an episode:

```bash
telephone dev recover DATASET_PATH
```

The native app can implement the shared wire contract from
[`contracts/v1`](contracts/v1) and the signing decision in
[`ADR 0005`](docs/adr/0005-authenticated-udp-teleoperation.md). The repository
currently uses an authenticated mock phone for end-to-end native UDP tests. The
Galaxy QR client is a device-test transport; product network onboarding and the
commercial app itself are not claimed as implemented.

Native Android/iOS implementations must follow
[`NATIVE_APP_REQUIREMENTS.md`](docs/app/NATIVE_APP_REQUIREMENTS.md). Before the
native apps exist, the Galaxy WebXR adapter can drive the same Telephone
`LiftCube-v0` session with `telephone webxr`; its exact scope and manual checklist are documented in
[`GALAXY_WEBXR_SMOKE_TEST.md`](docs/phase-4/GALAXY_WEBXR_SMOKE_TEST.md).
Contact vibration and lifecycle-stop review uses
[`GALAXY_HAPTIC_SMOKE_TEST.md`](docs/phase-5/GALAXY_HAPTIC_SMOKE_TEST.md).
LeRobot recording review uses
[`GALAXY_RECORDING_SMOKE_TEST.md`](docs/phase-6/GALAXY_RECORDING_SMOKE_TEST.md).
