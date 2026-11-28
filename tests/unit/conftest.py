from pathlib import Path

import pytest

from ensureconda import CondaExecutable

from conda_lock import invoke_conda


@pytest.fixture(autouse=True)
def describe_executables_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Describe executables without running them.

    These tests name executables that do not exist, such as "micromamba" or
    "/solver", and replace subprocess. The version is unknown unless a test
    sets one.
    """

    def identify(conda: str) -> CondaExecutable:
        path = Path(conda)
        if path.name == "micromamba":
            return CondaExecutable(path, "micromamba", None)
        if path.name == "mamba":
            return CondaExecutable(path, "mamba", None)
        return CondaExecutable(path, "conda", None)

    monkeypatch.setattr(invoke_conda, "_identify", identify)
