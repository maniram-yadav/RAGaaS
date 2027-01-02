"""`pytest --require-services`: passing means that every test ran, on all four real services.

Without the option, a skipped test or a service that no test uses any more
doesn't change the result. CI must notice both.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import pytest

from tests.services import IMAGES, StartedService, started_services


def add_option(parser: pytest.Parser) -> None:
    parser.addoption(
        "--require-services",
        action="store_true",
        help="fail if a test was skipped or deselected, or if any of "
        f"{', '.join(IMAGES)} was not started",
    )


class RequireServices:
    """The plugin that the option turns on."""

    def __init__(self, started: Sequence[StartedService] = started_services) -> None:
        self._started = started
        self._not_run: list[str] = []

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.skipped:
            self._not_run.append(f"skipped: {report.nodeid}")

    def pytest_deselected(self, items: Sequence[pytest.Item]) -> None:
        self._not_run += [f"deselected: {item.nodeid}" for item in items]

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped:  # also an expected failure
            self._not_run.append(f"skipped: {report.nodeid}")

    def _problems(self) -> list[str]:
        names = {service.name for service in self._started}
        return [f"not started: {name}" for name in IMAGES if name not in names] + self._not_run

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if session.exitstatus == pytest.ExitCode.OK and self._problems():
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        terminalreporter.section("required services")
        for service, count in sorted(
            Counter((service.name, service.version) for service in self._started).items()
        ):
            terminalreporter.write_line(f"{' '.join(service)}: started {count} times")
        for problem in self._problems():
            terminalreporter.write_line(f"ERROR {problem}", red=True)
