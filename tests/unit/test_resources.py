from __future__ import annotations

from pathlib import Path

from telephone.resources import read_text


def test_dashboard_resource_does_not_depend_on_working_directory(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    html = read_text("telephone.dashboard.static", "index.html")

    assert "Telephone" in html
    assert "/api/status" in html


def test_webxr_haptic_resource_has_ttl_and_lifecycle_stops(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    html = read_text("telephone.transports.static", "webxr.html")

    assert "class HapticController" in html
    assert "feedback.intensity" in html
    assert "feedback.ttl_ms" in html
    assert "navigator.vibrate(0)" in html
    assert 'id="test-haptics"' not in html
    assert 'id="haptic-details"' not in html
    assert 'id="camera-count"' in html
    assert 'id="camera-adjust"' in html
    assert 'id="connection"' in html
    assert "touch-action: pan-y" in html
    assert "touch-action: none; user-select: none" in html
    assert "overflow-y: auto" in html
    assert 'class="control-dock"' in html
    assert 'document.addEventListener("visibilitychange"' in html
    assert 'window.addEventListener("pagehide"' in html
