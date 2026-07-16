from __future__ import annotations

import json
from pathlib import Path

from scripts.phase0.validate_contracts import CASES
from scripts.phase0.validate_contracts import main as validate_contracts

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def test_phase_zero_contracts_and_fixtures_remain_machine_readable(capsys) -> None:
    contract_root = REPOSITORY_ROOT / "contracts" / "v1"
    schemas = sorted((contract_root / "schemas").glob("*.schema.json"))
    fixtures = sorted((contract_root / "fixtures").rglob("*.json"))

    assert len(schemas) >= 5
    assert len(fixtures) >= 11
    for path in [*schemas, *fixtures]:
        assert isinstance(json.loads(path.read_text(encoding="utf-8")), dict), path

    validate_contracts()
    output = capsys.readouterr().out
    assert f"Validated {len(CASES)} protocol fixtures" in output
