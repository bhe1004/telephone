import argparse
import dataclasses
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _bootstrap_python_path() -> None:
    """Keep ROS overlays from shadowing the active conda environment."""
    os.environ.pop("PYTHONPATH", None)
    sys.path[:] = [
        path for path in sys.path
        if "/opt/ros/" not in path and "/ros2_ws/" not in path
    ]

    env_site_paths = [
        sysconfig.get_paths().get("purelib"),
        sysconfig.get_paths().get("platlib"),
    ]
    for path in reversed([p for p in env_site_paths if p]):
        if path in sys.path:
            sys.path.remove(path)
        sys.path.insert(0, path)

    root = str(ROOT)
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)


_bootstrap_python_path()

from config_loader import load_configs
from franka_env.control.joint_pd import JointPDController
from franka_env.control.kinematics import PinocchioKinematics
from franka_env.env.franka_scene import FrankaScene
from franka_env.env.mujoco_viewer import ViewerOverlay, launch_passive
from teleop_algo import (
    PhoneTeleopState,
    TeleopPoseController,
    TeleopWebServer,
    WebXRTeleopState,
)


_TRY_CLOUDFLARE_RE = re.compile(r"https://[-a-zA-Z0-9]+\.trycloudflare\.com")


def parse_args():
    parser = argparse.ArgumentParser(description="iPhone-driven Franka MuJoCo EE teleoperation.")
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Optional directory with override json files "
        "(teleop.json / environment.json).",
    )
    parser.add_argument(
        "--device",
        type=str,
        choices=["ios", "android"],
        default="ios",
        help="iphone => accelerometer/orientation page; "
        "android => Galaxy WebXR (ARCore) 6DOF pose page.",
    )
    parser.add_argument("--host", type=str, default=None, help="Override teleop WebSocket host.")
    parser.add_argument("--port", type=int, default=None, help="Override teleop WebSocket port.")
    parser.add_argument("--no-tunnel", action="store_true", help="Do not start cloudflared.")
    parser.add_argument(
        "--record",
        type=str,
        default=None,
        metavar="PATH.npz",
        help="Record the teleop episode and save it as a DIVAS demo .npz "
        "(recording starts at each Calibrate / Zero).",
    )
    parser.add_argument(
        "--tunnel-timeout",
        type=float,
        default=20.0,
        help="Seconds to wait for the cloudflared public URL before continuing.",
    )
    return parser.parse_args()


def _server_config(base_config, args):
    updates = {}
    if args.host is not None:
        updates["host"] = args.host
    if args.port is not None:
        updates["port"] = args.port
    return dataclasses.replace(base_config, **updates) if updates else base_config


def _display_url(server_config) -> str:
    host = server_config.host
    if host == "0.0.0.0":
        host = "<this-computer-ip>"
    return f"http://{host}:{server_config.port}/"


def _print_terminal_qr(url: str) -> bool:
    try:
        import qrcode
    except ImportError:
        return False

    qr = qrcode.QRCode(border=2)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    black = "\033[40m  \033[0m"
    white = "\033[47m  \033[0m"

    print("\nScan this QR code with the iPhone Camera app:")
    for row in matrix:
        print("".join(black if cell else white for cell in row))
    print(url + "\n")
    return True


class CloudflaredTunnel:
    def __init__(self, local_url: str):
        self.local_url = local_url
        self.process: subprocess.Popen | None = None
        self.public_url: str | None = None
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._recent_lines: list[str] = []

    def start(self) -> None:
        if shutil.which("cloudflared") is None:
            print("cloudflared not found; tunnel disabled.")
            self._ready.set()
            return

        self.process = subprocess.Popen(
            ["cloudflared", "tunnel", "--url", self.local_url],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        self._thread = threading.Thread(target=self._read_output, name="cloudflared-output", daemon=True)
        self._thread.start()

    def wait_for_url(self, timeout: float) -> str | None:
        self._ready.wait(timeout=max(0.0, timeout))
        return self.public_url

    def stop(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=3.0)

    def _read_output(self) -> None:
        if self.process is None or self.process.stdout is None:
            self._ready.set()
            return

        for line in self.process.stdout:
            text = line.strip()
            if text:
                self._recent_lines.append(text)
                self._recent_lines = self._recent_lines[-8:]
            match = _TRY_CLOUDFLARE_RE.search(text)
            if match and self.public_url is None:
                self.public_url = match.group(0)
                self._ready.set()

        self._ready.set()

    def recent_output(self) -> str:
        return "\n".join(self._recent_lines)


def main():
    args = parse_args()
    cfg = load_configs(args.config)
    server_config = _server_config(cfg.teleop.server, args)
    if args.device == "android":
        server_config = dataclasses.replace(server_config, index_path=ROOT / "index_webxr.html")
    tunnel: CloudflaredTunnel | None = None

    scene = FrankaScene(cfg.environment.robot, obstacles=cfg.environment.obstacles)
    joint_controller = JointPDController(scene, cfg.environment.control)
    kinematics = PinocchioKinematics(
        scene,
        cfg.environment.stabilization,
        cfg.environment.pinocchio_xml_name,
    )
    viewer_config = cfg.environment.viewer
    overlay = ViewerOverlay(scene, viewer_config)
    if args.device == "android":
        teleop_state = WebXRTeleopState(cfg.teleop.webxr)
    else:
        teleop_state = PhoneTeleopState(cfg.teleop.phone)
    teleop_controller = TeleopPoseController(
        scene=scene,
        kinematics=kinematics,
        joint_controller=joint_controller,
        teleop_state=teleop_state,
        teleop_config=cfg.teleop.control,
        control_rate=cfg.environment.stabilization.control_rate,
        viewer_speed=viewer_config.speed,
        overlay=overlay,
        record_path=args.record,
    )
    web_server = TeleopWebServer(teleop_state, server_config)

    teleop_controller.reset()
    web_server.start()
    print(f"Local teleop page: {_display_url(server_config)}")

    if not args.no_tunnel:
        local_url = f"http://localhost:{server_config.port}"
        tunnel = CloudflaredTunnel(local_url)
        tunnel.start()
        print(f"Waiting for cloudflared tunnel URL for {local_url} ...")
        public_url = tunnel.wait_for_url(args.tunnel_timeout)
        if public_url is None:
            print("cloudflared URL was not ready yet.")
            recent_output = tunnel.recent_output()
            if recent_output:
                print(recent_output)
        else:
            print(f"Cloudflare teleop page: {public_url}")
            if not _print_terminal_qr(public_url):
                print("Install qrcode to print a terminal QR: python -m pip install qrcode")

    if args.device == "android":
        print("Open it on the Galaxy (Chrome), tap Start AR, then Calibrate / Zero, then Hold to Control.")
    else:
        print("Open it on the iPhone, tap Start Sensors, then Calibrate / Zero, then Hold to Control.")

    try:
        with launch_passive(scene) as viewer:
            overlay.configure_camera(viewer)
            while viewer.is_running():
                teleop_controller.step(viewer)
    finally:
        teleop_controller.save_recording()
        web_server.stop()
        if tunnel is not None:
            tunnel.stop()


if __name__ == "__main__":
    main()
