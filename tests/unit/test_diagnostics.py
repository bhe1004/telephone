from __future__ import annotations

import json
from pathlib import Path

from telephone.config import RuntimeConfig, RuntimePaths
from telephone.diagnostics import run_doctor


def _config(tmp_path: Path) -> RuntimeConfig:
    paths = RuntimePaths(
        config_dir=tmp_path / "missing-config",
        data_dir=tmp_path / "missing-data",
        cache_dir=tmp_path / "missing-cache",
        log_dir=tmp_path / "missing-logs",
        dataset_root=tmp_path / "missing-datasets",
    )
    return RuntimeConfig(paths=paths, dashboard_port=0)


def test_doctor_is_serializable_and_does_not_create_paths(tmp_path: Path) -> None:
    config = _config(tmp_path)

    report = run_doctor(config)
    payload = json.loads(report.to_json())

    assert payload["status"] in {"PASS", "FAIL"}
    assert {check["name"] for check in payload["checks"]} >= {
        "python",
        "package:telephone",
        "package:aiohttp",
        "package:cryptography",
        "package:lerobot",
        "package:pandas",
        "package:pyarrow",
        "package:pygame",
        "package:qrcode",
        "camera-preview-display",
        "executable:cloudflared",
        "dashboard-bind",
        "path:dataset",
        "binary-stack-origin",
        "native-lan-address",
        "huggingface-credential",
    }
    assert "Overall:" in report.to_text()
    assert not config.paths.config_dir.exists()
    assert not config.paths.dataset_root.exists()


def test_doctor_reports_hf_presence_without_serializing_credential(
    tmp_path: Path, monkeypatch
) -> None:
    secret = "hf_support_report_must_not_include_this_value"
    monkeypatch.setenv("HF_TOKEN", secret)

    report = run_doctor(_config(tmp_path)).to_json()

    assert "configured via HF_TOKEN" in report
    assert secret not in report


def test_doctor_rejects_file_where_directory_is_required(tmp_path: Path) -> None:
    dataset_file = tmp_path / "dataset"
    dataset_file.write_text("not a directory", encoding="utf-8")
    paths = RuntimePaths(
        config_dir=tmp_path,
        data_dir=tmp_path,
        cache_dir=tmp_path,
        log_dir=tmp_path,
        dataset_root=dataset_file,
    )

    report = run_doctor(RuntimeConfig(paths=paths, dashboard_port=0))
    dataset_check = next(check for check in report.checks if check.name == "path:dataset")

    assert dataset_check.status.value == "FAIL"
    assert "not a directory" in dataset_check.summary
