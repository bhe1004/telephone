"""Lifecycle wrapper for an ephemeral Cloudflare HTTPS tunnel."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections import deque
from threading import Event, Thread

from telephone.errors import NetworkError

_PUBLIC_URL = re.compile(r"https://[-a-zA-Z0-9]+\.trycloudflare\.com")


class CloudflareTunnel:
    def __init__(self, local_url: str) -> None:
        if not local_url:
            raise ValueError("local_url must be non-empty.")
        self.local_url = local_url
        self.public_url: str | None = None
        self._process: subprocess.Popen[str] | None = None
        self._thread: Thread | None = None
        self._ready = Event()
        self._recent_lines: deque[str] = deque(maxlen=12)

    def start(self) -> None:
        if self._process is not None:
            return
        executable = shutil.which("cloudflared")
        if executable is None:
            raise NetworkError(
                "cloudflared is required for Galaxy WebXR HTTPS.",
                hint="Install cloudflared, then run `telephone webxr` again.",
            )
        try:
            process = subprocess.Popen(
                [executable, "tunnel", "--url", self.local_url],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except OSError as error:
            raise NetworkError("Could not start cloudflared.", hint=str(error)) from error
        self._process = process
        self._ready.clear()
        thread = Thread(target=self._read_output, name="telephone-cloudflared", daemon=True)
        self._thread = thread
        thread.start()

    def wait_for_url(self, timeout_s: float = 20.0) -> str:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive.")
        self._ready.wait(timeout_s)
        if self.public_url is None:
            detail = "\n".join(self._recent_lines)
            raise NetworkError(
                "Cloudflare did not provide a public URL before the timeout.",
                hint=detail or "Check the PC network connection and retry.",
            )
        return self.public_url

    def stop(self) -> None:
        process = self._process
        self._process = None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3.0)

    def _read_output(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            self._ready.set()
            return
        for line in process.stdout:
            text = line.strip()
            if text:
                self._recent_lines.append(text)
            match = _PUBLIC_URL.search(text)
            if match and self.public_url is None:
                self.public_url = match.group(0)
                self._ready.set()
        self._ready.set()

    def __enter__(self) -> CloudflareTunnel:
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()
