# Telephone

Telephone is an open-source PC runtime for smartphone-driven robot teleoperation and LeRobot data collection.

The project is currently under active development. The MuJoCo `LiftCube-v0` environment runs with four
robots:

| Robot | Arms | Action | State |
|---|---|---|---|
| `Franka-v0` (Franka Research 3) | 1 | `(7,)` | `(22,)` |
| `UR5e-v0` (UR5e + Robotiq 2F-85) | 1 | `(7,)` | `(20,)` |
| `SO101-v0` (SO-101) | 1 | `(7,)` | `(18,)` |
| `OpenArm-v0` (OpenArm, bimanual) | 2 | `(14,)` | `(44,)` |

Each arm contributes a 7-value action block and a `2n + 8` state block (n = joints per arm); see
[`contracts/v1/README.md`](contracts/v1/README.md). The public runtime starts with one command:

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

Pick the robot with `--robot` (default: the environment's first robot). A two-arm robot prints one QR
code per arm: each phone drives its own arm, and either phone's STOP stops both.

```bash
telephone webxr --robot OpenArm-v0
```

The phone page has three screens:

- **Start screen.** It shows a three-step checklist: PC connection, cameras and AR. It has one
  button. The first tap sends the camera choice (change it with `Change`) to the PC. Once the
  cameras are ready, the button starts AR. There is no neutral-pose step: every clutch press
  takes the phone's pose at that moment as the reference.
- **Control screen.** It has three controls:
  - the clutch, a large circle centred about a third of the way up the screen;
  - the gripper toggle just above it;
  - `STOP`, which stays in the same corner of every screen.

  In Record mode, one button at the top starts an episode and finishes it, or cancels it while
  it is still empty. After the episode a review sheet offers Save, Retry and a long-press Discard.
- **Settings screen (⚙).** Opening it releases the clutch. It holds everything not needed while
  moving the robot:
  - the robot's motion sensitivity (see below);
  - haptics on or off, and a vibration test;
  - the language, Korean or English;
  - diagnostics;
  - the two-tap `End session & save…`.

  Haptics and language are saved in this phone's browser storage for the PC's address.

The phone's `End session & save…` (tap twice) and Ctrl+C both finalize the dataset. Only episodes that
already completed `Save episode` are kept; an active or review-only episode is aborted. Telephone
prints `Dataset finalized.` only after LeRobot finalization succeeds. A writer/finalization failure
is propagated as a CLI error instead of being reported as success.

`End session & save` also works while the PC camera setup window is open. During finalization, Ctrl+C,
closing the terminal (SIGHUP) and `kill` (SIGTERM) are ignored until the dataset is written; only
SIGKILL can still interrupt it.

Current known limitations:

- The GUI/headless OpenCV dependency boundary is not release-ready, as described above.
- WebXR pose updates travel over one browser WebSocket (TCP), so a lost packet delays the poses
  behind it. The native app's UDP data plane does not have this problem.

### Arm control and operator settings

Each 30 Hz action is a corrective Cartesian step. By default (`ik_pd`) it is solved with damped
least-squares IK and tracked by a 600 Hz joint PD loop. The joint target is ramped across the
physics substeps with low-passed velocity feedforward. The IK is seeded from the previous command
so the elbow stays on one branch. A nullspace term keeps joints away from their limits. A solution
that would collide with the arm itself is rejected. `cartesian_impedance` replaces IK with a
torque-space Cartesian spring, which is compliant in contact. Both report
`controller_warning` (`target_unreachable`, `self_collision`, `joint_limit`, `near_singularity`)
in step info. The runner forwards it to the phone as `tracking_<warning>`, and WebXR shows it as
a hint. The chosen controller and its configuration are written to each episode's metadata, and
`telephone dev replay` replays under the same controller.

Phone motion is smoothed with a One-Euro filter and a small backlash deadband. It is then passed
through a setpoint limiter that bounds linear and angular speed and acceleration. While the
limiter is active the phone shows `tracking_speed_limited`. These settings are PC-local; the
frozen phone contracts do not carry them. Set them in the config file:

```json
{
  "config_version": 1,
  "teleop": {
    "controller": "ik_pd",
    "motion": {"translation_scale": 0.5, "max_linear_speed_m_s": 0.3, "filter_enabled": true}
  }
}
```

You can also set them on the dashboard (`telephone dashboard`, applied after a restart), or for
one run:

```bash
telephone webxr --controller cartesian_impedance --motion translation_scale=0.5 --motion filter_enabled=false
```

Each robot also has its own profile in `robot_profiles.json`, next to the config file. The phone's
settings screen edits it, and so does the dashboard's "Robot profiles" section. The phone can
change four values, each within a fixed range:

| Setting | Phone range |
|---|---|
| `translation_scale` | 0.25–2.0 |
| `rotation_scale` | 0.25–2.0 |
| `max_linear_speed_m_s` | 0.05–0.5 m/s |
| `position_min_cutoff_hz` | 0.3–3.0 Hz (shake filter: light 2.0 / normal 1.0 / strong 0.5) |

Changing the speed limit also scales `max_linear_acceleration_m_s2` by the same ratio.

When the same setting is given in several places, the later one wins:

1. code defaults
2. `teleop.motion` (shared by every robot)
3. the robot's profile
4. this run's `--motion`

The phone cannot change a setting that `--motion` fixed for the run, and `--motion` is never
written to the config file.

A phone change applies at the next clutch press. It is refused while an episode is in progress,
so each episode's `adapter` metadata records the values it was recorded with. The phone and the
PC exchange these changes as `webxr_settings` and `teleop_settings` WebXR-internal messages; the
frozen contracts are unchanged. The native app does not have a settings screen yet. It does,
however, run with the robot's saved profile.

Motion settings: `translation_scale`, `rotation_scale`, `max_translation_m`, `max_rotation_rad`,
`max_linear_speed_m_s`, `max_linear_acceleration_m_s2`, `max_angular_speed_rad_s`,
`max_angular_acceleration_rad_s2`, `limit_setpoint_motion`, `filter_enabled`,
`position_min_cutoff_hz`, `position_beta`, `rotation_min_cutoff_hz`, `rotation_beta`,
`derivative_cutoff_hz`, `position_deadband_m`, `rotation_deadband_rad`. Every value used is
recorded in the episode's `adapter` metadata.

### Robot and environment plugins

Installed packages can add robots and environments through entry points. Each entry point names a
`register(registry)` function, the same shape the built-ins use:

```toml
[project.entry-points."telephone.robots"]
my_arm = "my_package.telephone_plugin:register_robot"

[project.entry-points."telephone.environments"]
my_task = "my_package.telephone_plugin:register_environment"
```

Robot runtimes implement the hardware-agnostic `telephone.robots.RobotRuntime`. The simulated
controllers additionally need `MujocoRobotRuntime`, which adds model/data handles and torque
actuation. An environment that accepts a `controller` keyword lists the controllers in
`EnvironmentRegistration.controller_ids`. If a plugin fails to load, Telephone logs a warning and
skips it. Set `TELEPHONE_DISABLE_PLUGINS=1` to load only the built-ins.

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
