"""Make pytest use the same Python package precedence as the public CLI."""

from telephone.runtime_bootstrap import prefer_active_python_environment

prefer_active_python_environment()
