"""`--require-services` fails a run that only looks complete (STORY-060)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.require_services import RequireServices
from tests.services import IMAGES, StartedService

pytest_plugins = ["pytester"]

BACKEND = Path(__file__).resolve().parents[2]
ALL = [StartedService(name, "1.0") for name in IMAGES]


def _run(
    pytester: pytest.Pytester, source: str, *args: str, started: list[StartedService] = ALL
) -> tuple[int, str]:
    pytester.makepyfile(source)
    result = pytester.runpytest_inprocess(*args, plugins=[RequireServices(started)])
    return int(result.ret), result.stdout.str()


def test_a_complete_run_passes_and_lists_the_services(pytester: pytest.Pytester) -> None:
    code, output = _run(pytester, "def test_a(): pass", started=[*ALL, ALL[0]])

    assert code == pytest.ExitCode.OK
    assert "postgres 1.0: started 2 times" in output
    assert "qdrant 1.0: started 1 times" in output
    assert "ERROR" not in output


@pytest.mark.parametrize("missing", IMAGES)
def test_a_service_that_was_not_started_fails_the_run(
    pytester: pytest.Pytester, missing: str
) -> None:
    started = [service for service in ALL if service.name != missing]

    code, output = _run(pytester, "def test_a(): pass", started=started)

    assert code == pytest.ExitCode.TESTS_FAILED
    assert f"ERROR not started: {missing}" in output


@pytest.mark.parametrize(
    "source",
    [
        "import pytest\n@pytest.mark.skip\ndef test_b(): pass",
        "import pytest\ndef test_b(): pytest.skip('no Docker')",
        "import pytest\n@pytest.fixture\ndef f(): pytest.skip('no Docker')\ndef test_b(f): pass",
        "import pytest\n@pytest.mark.xfail\ndef test_b(): assert False",
        "import pytest\npytest.skip('no Docker', allow_module_level=True)",
        "import pytest\npytest.importorskip('no_such_module')",
    ],
    ids=["mark", "in the test", "in a fixture", "xfail", "module", "missing import"],
)
def test_a_skipped_test_fails_the_run(pytester: pytest.Pytester, source: str) -> None:
    pytester.makepyfile(test_passing="def test_a(): pass")

    code, output = _run(pytester, source)

    assert code == pytest.ExitCode.TESTS_FAILED
    assert "ERROR skipped: " in output


def test_a_deselected_test_fails_the_run(pytester: pytest.Pytester) -> None:
    code, output = _run(pytester, "def test_a(): pass\ndef test_b(): pass", "-k", "not test_b")

    assert code == pytest.ExitCode.TESTS_FAILED
    assert "ERROR deselected: " in output and "::test_b" in output


def test_other_failures_keep_their_exit_code(pytester: pytest.Pytester) -> None:
    code, _ = _run(pytester, "", started=[])

    assert code == pytest.ExitCode.NO_TESTS_COLLECTED


def test_the_option_turns_the_check_on() -> None:
    """Of the real suite: these tests pass, but use no service."""
    command = [sys.executable, "-m", "pytest", "tests/unit/core/test_settings.py"]

    without = subprocess.run(command, cwd=BACKEND, capture_output=True, text=True)
    required = subprocess.run(
        [*command, "--require-services"], cwd=BACKEND, capture_output=True, text=True
    )

    assert without.returncode == pytest.ExitCode.OK, without.stdout
    assert required.returncode == pytest.ExitCode.TESTS_FAILED, required.stdout
    assert "ERROR not started: mongo" in required.stdout


def test_the_images_are_those_of_docker_compose() -> None:
    compose = yaml.safe_load((BACKEND.parent / "docker-compose.yml").read_text("utf-8"))

    assert {name: service["image"] for name, service in compose["services"].items()} == IMAGES
