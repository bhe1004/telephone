"""Read-only installation diagnostics."""

from telephone.diagnostics.doctor import run_doctor
from telephone.diagnostics.report import CheckResult, CheckStatus, DoctorReport

__all__ = ["CheckResult", "CheckStatus", "DoctorReport", "run_doctor"]
