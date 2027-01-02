"""Every implementation of an interface must be registered for its contract tests."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pytest

from app.domain.users.repository import IUserRepository
from app.infrastructure.db.mongo.user_repository import MongoUserRepository
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from tests.contract.discovery import (
    app_modules,
    contract_modules,
    find_implementations,
    find_problems,
    import_modules,
)
from tests.contract.exemptions import EXEMPT_IMPLEMENTATIONS, EXEMPT_INTERFACES


def test_every_implementation_is_registered_or_exempt() -> None:
    problems = find_problems(
        app_modules(), contract_modules(), EXEMPT_INTERFACES, EXEMPT_IMPLEMENTATIONS
    )

    assert not problems, "\n" + "\n".join(problems)


# --- The check itself ----------------------------------------------------------

Import = Callable[[dict[str, str]], list[ModuleType]]

INTERFACE = """
from abc import ABC, abstractmethod

class IThing(ABC):
    @abstractmethod
    def do(self): ...

class BaseThing(IThing):
    '''Shared code, still abstract.'''

class OldThing(BaseThing):
    def do(self): ...
"""
NEW_THING = """
from sample.things import BaseThing

class NewThing(BaseThing):
    def do(self): ...
"""
CONTRACTS = """
from sample.things import IThing, OldThing
from tests.contract.framework import Contract

class ThingContract(Contract):
    interface = IThing

    def test_do(self): ...

class TestOldThing(ThingContract):
    implementation = OldThing
"""
REGISTER_NEW_THING = """
from sample.new.thing import NewThing
from sample_contracts import ThingContract

class TestNewThing(ThingContract):
    implementation = NewThing
"""


@pytest.fixture
def modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Import]:
    """Writes modules and imports them, like those of `app`."""
    monkeypatch.syspath_prepend(tmp_path)
    before = set(sys.modules)

    def write_and_import(files: dict[str, str]) -> list[ModuleType]:
        for name, source in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
        imported = []
        for name in files:
            imported += import_modules(tmp_path, name)
        return imported

    yield write_and_import
    for name in set(sys.modules) - before:
        if name.startswith("sample"):
            del sys.modules[name]


def test_an_unregistered_implementation_is_reported(modules: Import) -> None:
    """The acceptance criterion: also in a new directory, and through a shared base class."""
    app = modules({"sample/things.py": INTERFACE, "sample/new/thing.py": NEW_THING})
    contracts = modules({"sample_contracts.py": CONTRACTS})

    (problem,) = find_problems(app, contracts, {}, {})
    assert "sample.new.thing.NewThing implements IThing" in problem

    contracts += modules({"sample_new_contracts.py": REGISTER_NEW_THING})
    assert find_problems(app, contracts, {}, {}) == []


def test_an_unregistered_implementation_of_a_real_interface_is_reported(
    modules: Import,
) -> None:
    new_backend = modules(
        {
            "sample/repository.py": """
from app.infrastructure.db.mongo.user_repository import MongoUserRepository

class SqliteUserRepository(MongoUserRepository): ...
"""
        }
    )

    problems = find_problems(
        [*app_modules(), *new_backend],
        contract_modules(),
        EXEMPT_INTERFACES,
        EXEMPT_IMPLEMENTATIONS,
    )

    expected = "sample.repository.SqliteUserRepository implements IUserRepository"
    assert any(expected in problem for problem in problems)


def test_the_implementations_in_app_are_found() -> None:
    """The check would pass without comparing anything if it stopped finding them."""
    found = find_implementations(app_modules())

    assert set(found[IUserRepository]) == {MongoUserRepository, PostgresUserRepository}


def test_exemptions_are_accepted_until_they_are_outdated(modules: Import) -> None:
    app = modules({"sample/things.py": INTERFACE, "sample/new/thing.py": NEW_THING})
    contracts = modules({"sample_contracts.py": CONTRACTS})
    interface, old, new = app[0].IThing, app[0].OldThing, app[1].NewThing

    assert find_problems(app, [], {interface: "Reason"}, {}) == []
    assert find_problems(app, contracts, {}, {new: "Reason"}) == []

    def problems(interfaces: dict[type, str], implementations: dict[type, str]) -> str:
        return "\n".join(find_problems(app, contracts, interfaces, implementations))

    assert "IThing is exempt, but has contract tests" in problems({interface: "Reason"}, {})
    assert "OldThing is exempt, but has contract tests" in problems({}, {old: "Reason"})
    assert "NewThing is exempt without a reason" in problems({}, {new: " "})
    assert "int is exempt, but is no interface" in problems({int: "Reason"}, {})
    assert "int is exempt, but implements no interface" in problems({}, {int: "Reason"})


def test_a_registration_that_tests_nothing_is_reported(modules: Import) -> None:
    app = modules({"sample/things.py": INTERFACE})
    contracts = modules(
        {
            "sample_contracts.py": """
from sample.things import IThing, OldThing
from tests.contract.framework import Contract

class TestWithoutTests(Contract):
    interface = IThing
    implementation = OldThing

class TestIncomplete(Contract):
    interface = IThing

    def test_do(self): ...

class TestOther(TestIncomplete):
    implementation = int
"""
        }
    )

    problems = find_problems(app, contracts, {}, {})

    assert problems == [
        "sample_contracts.TestWithoutTests has no tests",
        "sample_contracts.TestIncomplete must set `interface` and `implementation`",
        "sample_contracts.TestOther registers int, which doesn't implement IThing",
    ]


def test_a_protocol_needs_an_exemption(modules: Import) -> None:
    (module,) = modules(
        {
            "sample/port.py": """
from typing import Protocol

class Port(Protocol):
    def do(self): ...
"""
        }
    )

    (problem,) = find_problems([module], [], {}, {})
    assert "sample.port.Port is a Protocol" in problem
    assert find_problems([module], [], {module.Port: "Reason"}, {}) == []
