"""The framework of the contract tests: one suite per interface, for every implementation of it.

A suite is a subclass of `Contract` with the tests of one interface. It runs against an
implementation by a subclass of its own, whose name begins with `Test`:

    class UserRepositoryContract(Contract):
        interface = IUserRepository
        ...

    class TestPostgresUserRepository(OnPostgres, UserRepositoryContract):
        implementation = PostgresUserRepository

Naming the `implementation` is what registers it. `test_registration.py` finds every
implementation in `app`, and fails for those that are neither registered nor listed in
`exemptions.py`.
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest


class Contract:
    """The base class of every suite."""

    interface: ClassVar[type]
    implementation: ClassVar[type]

    @pytest.fixture
    def subject(self) -> Any:
        """The object that the tests of the suite use."""
        raise NotImplementedError("Every contract says what its tests run against")

    async def test_runs_against_the_registered_implementation(self, subject: Any) -> None:
        """Otherwise a class could be registered without being tested."""
        assert type(subject) is self.implementation
