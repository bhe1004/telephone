# Telephone

Telephone is an open-source PC runtime for smartphone-driven robot teleoperation and LeRobot data collection.

The project is currently under active development. The first supported simulation combination is the MuJoCo `LiftCube-v0` environment with the `Franka-v0` robot. The public runtime starts with one command:

```bash
telephone
```

This starts the localhost PC dashboard and prints an app-only `telephone://pair` QR for the future Telephone
Android app. Browser device testing remains an explicit `telephone webxr` command.

Project decisions and implementation status are documented in:

- [`IMPLEMENTATION_GUIDE.md`](IMPLEMENTATION_GUIDE.md)
- [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md)

Developer installation:

```bash
python -m pip install -e ".[dev]"
# The current PC camera preview uses cv2.imshow and requires the GUI wheel.
python -m pip install --force-reinstall --no-deps opencv-python==4.12.0.88
telephone doctor
```

LeRobot 0.4.4 declares `opencv-python-headless`, while the current desktop camera setup requires the
GUI `opencv-python` wheel. Both distributions own the same `cv2` files, so this is a known release
packaging blocker. The command above reproduces the current development runtime, but it is not yet a
clean `pip check`-passing release dependency set.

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

The Phase 7 contract baseline has 55 accepted/rejected protocol fixtures, four cross-language typed-HMAC
vectors and an Android result gate. Camera adjustment uses an OpenCV selected-camera window together with the
MuJoCo viewer, where a red marker shows the active camera position and direction.

Galaxy WebXR recording test:

```bash
telephone webxr --record
```

The phone's `End session & save` button and Ctrl+C both finalize the dataset. Only episodes that
already completed `Save episode` are kept; an active or review-only episode is aborted. Telephone
prints `Dataset finalized.` only after LeRobot finalization succeeds. A writer/finalization failure
is propagated as a CLI error instead of being reported as success.

Current known limitations:

- `End session & save` is processed after the PC camera setup window exits if it is tapped during setup.
- The GUI/headless OpenCV dependency boundary is not release-ready, as described above.
- During CLI shutdown, do not send a second Ctrl+C or close the terminal while finalization is in progress.

Replay a saved episode:

```bash
telephone dev replay DATASET_PATH --episode 0
```

Recover Telephone metadata if a process stopped after LeRobot committed an episode:

```bash
telephone dev recover DATASET_PATH
```

The native app can implement the frozen control/data contracts from
[`contracts/v1`](contracts/v1). The PC runtime now provides app-only QR onboarding, pinned WSS control,
authenticated UDP Teleop/haptics, camera setup, full Record commands and dataset finalization. A network-only
mock app verifies the public wire; the commercial Android app itself is not yet in this repository.

Native Android/iOS implementations must follow
[`NATIVE_APP_REQUIREMENTS.md`](docs/app/NATIVE_APP_REQUIREMENTS.md). Before the
native apps exist, the Galaxy WebXR adapter can drive the same Telephone
`LiftCube-v0` session with `telephone webxr`; its exact scope and manual checklist are documented in
[`GALAXY_WEBXR_SMOKE_TEST.md`](docs/phase-4/GALAXY_WEBXR_SMOKE_TEST.md).

Android implementation handoff:

- [`ANDROID_ONBOARDING_AND_PC_BOUNDARIES.md`](docs/app/ANDROID_ONBOARDING_AND_PC_BOUNDARIES.md)
- [`ANDROID_TELEOP_IMPLEMENTATION.md`](docs/app/ANDROID_TELEOP_IMPLEMENTATION.md)
- [`ANDROID_CAMERA_AND_RECORDING.md`](docs/app/ANDROID_CAMERA_AND_RECORDING.md)
- [`ANDROID_CONFORMANCE.md`](docs/app/ANDROID_CONFORMANCE.md)
- [`ANDROID_APP_IMPLEMENTATION_CHECKLIST.md`](docs/app/ANDROID_APP_IMPLEMENTATION_CHECKLIST.md)

Validate the frozen app bundle now, then validate an Android-generated result after the app exists:

```bash
python scripts/phase7/run_android_conformance.py
python scripts/phase7/run_android_conformance.py \
  --result PATH/TO/android-conformance-result.json
```

Contact vibration and lifecycle-stop review uses
[`GALAXY_HAPTIC_SMOKE_TEST.md`](docs/phase-5/GALAXY_HAPTIC_SMOKE_TEST.md).
LeRobot recording review uses
[`GALAXY_RECORDING_SMOKE_TEST.md`](docs/phase-6/GALAXY_RECORDING_SMOKE_TEST.md).
