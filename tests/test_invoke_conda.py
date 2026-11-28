import logging
import os
import subprocess
import sys
import time

from collections.abc import Callable
from pathlib import Path
from typing import IO

import pytest

from ensureconda import CondaExecutable
from packaging.version import Version

from conda_lock import invoke_conda
from conda_lock.invoke_conda import (
    _ensureconda,
    _invoke_conda,
    describe_executable,
    determine_conda_executable,
    is_mamba,
    is_micromamba,
)


FAKE_CONDA = Path(__file__).parent / "test-invoke-conda" / "fake_conda.py"


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX only")
@pytest.mark.parametrize(
    "exception_type", [RuntimeError, KeyboardInterrupt, pytest.fail.Exception]
)
@pytest.mark.parametrize(
    ("child", "grandchild"),
    [
        ("default", "default"),
        ("ignore", "ignore"),
        ("exit", "ignore"),  # The parent exits before the pipes close.
    ],
)
def test_invoke_conda_stops_child_tree_on_exception(
    tmp_path, monkeypatch, child, grandchild, exception_type
):
    monkeypatch.setenv("FAKE_CONDA_CHILD", child)
    monkeypatch.setenv("FAKE_CONDA_GRANDCHILD", grandchild)
    monkeypatch.setattr(invoke_conda, "_TERMINATE_GRACE_SECONDS", 0.5)
    interruption = exception_type("interrupted")

    def fail_once_the_grandchild_is_running(stderr: IO[str]) -> list[str]:
        assert stderr.readline() == "ready\n"
        raise interruption

    monkeypatch.setattr(
        invoke_conda, "_stderr_to_log", fail_once_the_grandchild_is_running
    )

    start = time.monotonic()
    with pytest.raises(exception_type, match="interrupted") as exc_info:
        _invoke_conda(
            sys.executable,
            prefix=str(tmp_path / "env"),
            name=None,
            command_args=[FAKE_CONDA, "create"],
        )
    assert exc_info.value is interruption
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "raises_permission_error"),
    [
        (0, "Z\nZ+\n", "", False),
        (1, "", "", False),
        (0, "S\n", "", True),
        (0, "Z\nS\n", "", True),
        (1, "", "ps failed", True),
        (2, "", "", True),
    ],
)
def test_macos_zombie_process_group(
    monkeypatch, returncode, stdout, stderr, raises_permission_error
):
    permission_error = PermissionError("cannot signal group")

    def deny_signal(pgid, sig):
        raise permission_error

    monkeypatch.setattr(invoke_conda.os, "killpg", deny_signal, raising=False)
    monkeypatch.setattr(invoke_conda.sys, "platform", "darwin")
    monkeypatch.setattr(
        invoke_conda.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, returncode, stdout, stderr
        ),
    )

    if raises_permission_error:
        with pytest.raises(PermissionError) as exc_info:
            invoke_conda._signal_process_group(123, 0)
        assert exc_info.value is permission_error
    else:
        assert invoke_conda._signal_process_group(123, 0) is False


@pytest.mark.parametrize(
    ("name", "version_output", "flavor", "version"),
    [
        ("conda", "conda 24.11.3", "conda", "24.11.3"),
        ("mamba", "mamba 1.5.12\nconda 24.11.3", "mamba", "1.5.12"),
        ("mamba", "2.9.0", "mamba", "2.9.0"),
        ("micromamba", "2.10.0", "micromamba", "2.10.0"),
        # Other names are recognized by what --version prints.
        ("mm", "2.10.0", "micromamba", "2.10.0"),
        ("micromamba-linux-64", "2.10.0", "micromamba", "2.10.0"),
        ("py-solver", "mamba 1.5.12\nconda 24.11.3", "mamba", "1.5.12"),
        ("conda-24", "conda 24.11.3", "conda", "24.11.3"),
    ],
)
def test_describe_executable(
    fake_executable: Callable[[str, str], Path],
    name: str,
    version_output: str,
    flavor: str,
    version: str,
) -> None:
    executable = fake_executable(name, version_output)
    described = describe_executable(executable)
    assert (described.path, described.flavor, described.version) == (
        executable,
        flavor,
        Version(version),
    )
    assert is_micromamba(executable) == (flavor == "micromamba")
    assert is_mamba(str(executable)) == (flavor == "mamba")


def test_describe_executable_treats_an_unrecognized_program_as_conda(
    fake_executable: Callable[[str, str], Path], caplog: pytest.LogCaptureFixture
) -> None:
    executable = fake_executable("wrapper", "usage: wrapper [options]")
    with caplog.at_level(logging.WARNING, logger="conda_lock.invoke_conda"):
        assert describe_executable(executable) == CondaExecutable(
            executable, "conda", None
        )
    assert f"Could not recognize {executable}; treating it as conda" in caplog.text


def test_describe_executable_finds_a_bare_name_on_path(
    fake_executable: Callable[[str, str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = fake_executable("conda-lock-test-mm", "2.10.0")
    monkeypatch.setenv("PATH", str(executable.parent), prepend=os.pathsep)
    # ensureconda alone would look for the name in the working directory.
    monkeypatch.chdir(tmp_path)
    assert describe_executable("conda-lock-test-mm") == CondaExecutable(
        executable, "micromamba", Version("2.10.0")
    )


def test_describe_executable_runs_the_program_once(
    fake_executable: Callable[[str, str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = fake_executable("mm", "2.10.0")
    real_identify = invoke_conda.identify
    calls = []

    def identify(path: str) -> CondaExecutable:
        calls.append(path)
        return real_identify(path)

    monkeypatch.setattr(invoke_conda, "identify", identify)
    assert is_micromamba(executable)
    assert not is_mamba(executable)
    assert describe_executable(str(executable)).version == Version("2.10.0")
    # Another spelling of the same file.
    monkeypatch.chdir(executable.parent)
    relative = os.path.join(os.curdir, executable.name)
    assert describe_executable(relative).version == Version("2.10.0")
    assert calls == [str(executable)]


def test_describe_executable_follows_the_working_directory(
    fake_executable: Callable[[str, str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    conda = fake_executable("solver", "conda 24.11.3")
    micromamba = fake_executable("solver", "2.10.0")
    relative = os.path.join(os.curdir, conda.name)

    monkeypatch.chdir(conda.parent)
    assert describe_executable(relative) == CondaExecutable(
        conda, "conda", Version("24.11.3")
    )
    # The same spelling now names another file.
    monkeypatch.chdir(micromamba.parent)
    assert describe_executable(relative) == CondaExecutable(
        micromamba, "micromamba", Version("2.10.0")
    )


def test_describe_executable_requires_a_program(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        describe_executable(tmp_path / "micromamba")
    with pytest.raises(FileNotFoundError):
        describe_executable(tmp_path)


@pytest.mark.parametrize("name", ["micromamba", "mm"])
def test_determine_conda_executable_ignores_the_flavor_of_the_target(
    fake_executable: Callable[[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    """ensureconda reports micromamba as conda when CONDA_EXE names it.

    See https://github.com/conda-incubator/ensureconda/issues/182.
    """
    executable = fake_executable(name, "2.10.0")
    monkeypatch.setattr(
        invoke_conda,
        "ensure",
        lambda targets, **kwargs: CondaExecutable(executable, "conda", None),
    )
    selected = determine_conda_executable(None, mamba=False, micromamba=False)
    assert selected == executable
    assert is_micromamba(selected)


@pytest.mark.parametrize(
    ("name", "version_output", "flavor"),
    [
        ("micromamba", "2.10.0", "micromamba"),
        ("mm", "2.10.0", "micromamba"),
        ("mamba", "mamba 1.5.12\nconda 24.11.3", "mamba"),
    ],
)
def test_executable_named_by_conda_exe_is_described_by_what_it_is(
    fake_executable: Callable[[str, str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    version_output: str,
    flavor: str,
) -> None:
    executable = fake_executable(name, version_output)
    monkeypatch.setenv("CONDA_EXE", str(executable))
    monkeypatch.setenv("PATH", str(tmp_path / "no-conda-here"))
    monkeypatch.setenv("ENSURECONDA_DATA_DIR", str(tmp_path / "no-conda-here"))
    selected = _ensureconda(conda=True)
    # ensureconda may stop offering such a file to the conda target.
    if selected is not None:
        assert selected == executable
        assert describe_executable(selected).flavor == flavor


@pytest.fixture
def no_automatic_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    def ensure(*args: object, **kwargs: object) -> None:
        raise AssertionError("ensureconda must not be asked for another executable")

    monkeypatch.setattr(invoke_conda, "ensure", ensure)


@pytest.mark.parametrize(
    "requested",
    [
        "conda-lock-test-typo",  # no such command
        os.path.join("typo", "micromamba"),  # no such file
        ".",
        "a-directory",
        os.path.join(".", "a-directory"),
    ],
)
def test_determine_conda_executable_fails_if_the_requested_one_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_automatic_selection: None,
    requested: str,
) -> None:
    (tmp_path / "a-directory").mkdir()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError, match="Could not find the conda executable") as e:
        determine_conda_executable(requested, mamba=True, micromamba=True)
    assert repr(requested) in str(e.value)


def test_determine_conda_executable_finds_the_requested_command_on_path(
    fake_executable: Callable[[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
    no_automatic_selection: None,
) -> None:
    executable = fake_executable("conda-lock-test-conda", "conda 24.11.3")
    monkeypatch.setenv("PATH", str(executable.parent), prepend=os.pathsep)
    found = determine_conda_executable(
        "conda-lock-test-conda", mamba=False, micromamba=False
    )
    assert Path(found) == executable


def test_determine_conda_executable_finds_the_requested_path_without_extension(
    fake_executable: Callable[[str, str], Path], no_automatic_selection: None
) -> None:
    # On Windows the stand-in is a .bat file; elsewhere it has no extension.
    executable = fake_executable("mm", "2.10.0")
    found = determine_conda_executable(
        str(executable.with_suffix("")), mamba=False, micromamba=False
    )
    assert Path(found) == executable


@pytest.mark.parametrize("pathext", [".COM;.EXE;.BAT;.CMD", ""])
def test_find_executable_reads_a_path_as_windows_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pathext: str
) -> None:
    # Python 3.11's shutil.which() does not add an extension to a path that
    # has a directory, so this must not depend on it.
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PATHEXT", pathext.replace(";", os.pathsep))
    requested = os.path.join(tmp_path, "conda")
    find = invoke_conda._find_executable

    (tmp_path / "conda").touch()
    assert find(requested) == requested  # better than nothing
    (tmp_path / "conda.BAT").touch()
    assert find(requested) == requested + ".BAT"
    assert find(requested + ".BAT") == requested + ".BAT"
    (tmp_path / "conda").unlink()
    assert find(requested) == requested + ".BAT"
    with pytest.raises(RuntimeError, match="Could not find the conda executable"):
        find(os.path.join(tmp_path, "mamba"))


def test_determine_conda_executable_returns_the_requested_path(
    fake_executable: Callable[[str, str], Path], no_automatic_selection: None
) -> None:
    executable = fake_executable("mm", "2.10.0")
    assert determine_conda_executable(executable, mamba=True, micromamba=False) == (
        executable
    )
    assert determine_conda_executable(
        str(executable), mamba=False, micromamba=False
    ) == str(executable)


@pytest.mark.skipif(sys.platform == "win32", reason="every file is executable")
def test_determine_conda_executable_fails_if_the_requested_file_cannot_run(
    tmp_path: Path, no_automatic_selection: None
) -> None:
    not_executable = tmp_path / "micromamba"
    not_executable.write_text("#!/bin/sh\necho 2.10.0\n")
    with pytest.raises(PermissionError, match="Not an executable file"):
        determine_conda_executable(not_executable, mamba=False, micromamba=False)


def test_determine_conda_executable_fails_if_nothing_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(invoke_conda, "ensure", lambda targets, **kwargs: None)
    with pytest.raises(RuntimeError, match="Could not find conda"):
        determine_conda_executable(None, mamba=True, micromamba=True)


def test_invoke_conda_logs_stdout_at_the_requested_level(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    program = "import sys; print('to stdout'); print('to stderr', file=sys.stderr)"

    def levels() -> dict[str, int]:
        found = {
            record.getMessage(): record.levelno
            for record in caplog.records
            if record.name == "root"  # what the program printed
        }
        caplog.clear()
        return found

    with caplog.at_level(logging.DEBUG):
        _invoke_conda(
            sys.executable,
            prefix=str(tmp_path / "env"),
            name=None,
            command_args=["-c", program],
        )
        assert levels() == {"to stdout": logging.INFO, "to stderr": logging.ERROR}
        _invoke_conda(
            sys.executable,
            prefix=str(tmp_path / "env"),
            name=None,
            command_args=["-c", program],
            stdout_level=logging.DEBUG,
        )
        assert levels() == {"to stdout": logging.DEBUG, "to stderr": logging.ERROR}


@pytest.mark.parametrize(
    ("name", "version_output", "problem"),
    [
        ("conda", "conda 4.6.14", "conda 4.6.14 at {path} is too old"),
        ("conda", "conda 4.7.5", None),
        ("conda_standalone", "conda 4.6.14", "conda_standalone 4.6.14 at {path}"),
        ("micromamba", "0.7.14", "conda-lock needs micromamba 0.8 or newer"),
        ("mm", "0.7.14", "micromamba 0.7.14 at {path} is too old"),
        ("micromamba", "0.8.0", None),
        ("micromamba", "not a version", None),
        ("conda", "conda 0.0.0.dev0+placeholder", None),
        ("mamba", "mamba 0.18.2\nconda 4.12.0", None),
        ("mamba", "mamba 1.5.3\nconda 23.10.0", None),
        (
            "mamba",
            "mamba 1.5.3\nconda 23.11.0",
            "mamba 1.5.3 at {path} cannot run the conda 23.11.0 it is installed with",
        ),
        ("mamba", "mamba 1.5.4\nconda 23.11.0", None),
        ("mamba", "2.0.0", None),
    ],
)
@pytest.mark.parametrize("requested", [True, False])
def test_determine_conda_executable_rejects_versions_known_to_fail(
    fake_executable: Callable[[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    version_output: str,
    problem: str | None,
    requested: bool,
) -> None:
    executable = fake_executable(name, version_output)
    monkeypatch.setattr(
        invoke_conda,
        "ensure",
        lambda targets, **kwargs: CondaExecutable(executable, "conda", None),
    )

    def determine() -> invoke_conda.PathLike:
        return determine_conda_executable(
            executable if requested else None, mamba=True, micromamba=False
        )

    if problem is None:
        assert determine() == executable
    else:
        with pytest.raises(RuntimeError) as e:
            determine()
        assert problem.format(path=executable) in str(e.value)
        assert "Upgrade it, or select another executable" in str(e.value)


@pytest.mark.parametrize("name", ["conda", "mamba", "micromamba", "wrapper"])
@pytest.mark.parametrize("requested", [True, False])
def test_determine_conda_executable_rejects_one_that_cannot_report_its_version(
    fake_executable: Callable[[str, str], Path],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    requested: bool,
) -> None:
    # micromamba 0.3.8 answers --version like this.
    executable = fake_executable(name, "The following argument was not expected")
    exit_line = "exit /b 109" if sys.platform == "win32" else "exit 109"
    executable.write_text(executable.read_text() + exit_line + "\n")
    monkeypatch.setattr(
        invoke_conda,
        "ensure",
        lambda targets, **kwargs: CondaExecutable(executable, "conda", None),
    )

    with pytest.raises(RuntimeError) as e:
        determine_conda_executable(
            executable if requested else None, mamba=True, micromamba=False
        )

    # No flavor is named: for "wrapper" it would only be a guess.
    assert str(e.value).startswith(f"{executable} does not report its version")
    assert "`--version` exited with status 109" in str(e.value)
    assert "Upgrade it, or select another executable" in str(e.value)


def test_version_report_gives_up_on_an_executable_that_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        executable = tmp_path / "conda.bat"
        executable.write_text("@echo off\nping -n 30 127.0.0.1 > nul\n")
    else:
        executable = tmp_path / "conda"
        executable.write_text("#!/bin/sh\nexec sleep 30\n")
        executable.chmod(0o755)
    monkeypatch.setattr(invoke_conda, "_VERSION_TIMEOUT_SECONDS", 0.5)
    with pytest.raises(RuntimeError) as e:
        invoke_conda._require_version_report(
            CondaExecutable(executable, "conda", None), "Upgrade it."
        )
    assert "`--version` did not finish within 0.5 seconds" in str(e.value)
    assert str(e.value).endswith("Upgrade it.")
