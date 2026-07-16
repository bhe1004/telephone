"""Serializable diagnostic report types."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from enum import Enum


class CheckStatus(str, Enum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: CheckStatus
    summary: str
    remediation: str | None = None


@dataclass(frozen=True)
class DoctorReport:
    checks: tuple[CheckResult, ...]

    @property
    def has_failures(self) -> bool:
        return any(check.status is CheckStatus.FAIL for check in self.checks)

    def as_dict(self) -> dict:
        return {
            "status": "FAIL" if self.has_failures else "PASS",
            "checks": [{**asdict(check), "status": check.status.value} for check in self.checks],
        }

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), indent=2, sort_keys=True)

    def to_text(self) -> str:
        lines: list[str] = []
        for check in self.checks:
            lines.append(f"{check.status.value:<4} {check.name}: {check.summary}")
            if check.remediation:
                lines.append(f"     Fix: {check.remediation}")
        overall = "FAIL" if self.has_failures else "PASS"
        lines.append(f"Overall: {overall}")
        return "\n".join(lines)
