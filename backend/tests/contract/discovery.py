"""Finds the interfaces of `app`, their implementations, and the ones without contract tests.

Everything is found by importing the modules, so nothing has to be listed to be checked.
Not found are classes defined inside a function, and implementations of a `Protocol` that
don't name it as a base. Every `Protocol` therefore needs an exemption.
"""

from __future__ import annotations

import importlib
import inspect
from abc import ABC
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Protocol

from tests.contract.framework import Contract

_BACKEND = Path(__file__).parents[2]

#: Alembic's scripts. They run when they are imported, and hold no implementations.
_MIGRATIONS = "app.infrastructure.db.postgres.migrations"

#: The tests every suite inherits. A suite with only these tests nothing.
_INHERITED_TESTS = {name for name in vars(Contract) if name.startswith("test")}


def app_modules() -> list[ModuleType]:
    """Import all of `app`. A module that can't be imported is an error."""
    return import_modules(_BACKEND, "app/**/*.py", skip=_MIGRATIONS)


def contract_modules() -> list[ModuleType]:
    """Import the modules of this directory that pytest collects."""
    return import_modules(_BACKEND, "tests/contract/test_*.py")


def import_modules(root: Path, pattern: str, skip: str | None = None) -> list[ModuleType]:
    """Import the files below `root`, which must be on `sys.path`.

    Files rather than packages are listed, as a directory without `__init__.py` is easy to miss.
    """
    names = []
    for path in sorted(root.glob(pattern)):
        parts = path.relative_to(root).with_suffix("").parts
        name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        if skip is None or not f"{name}.".startswith(f"{skip}."):
            names.append(name)
    return [importlib.import_module(name) for name in names]


def find_implementations(modules: Iterable[ModuleType]) -> dict[type, list[type]]:
    """Return every interface defined in `modules`, with its concrete implementations.

    An interface is an abstract class or `Protocol` that doesn't itself extend another one.
    """
    classes = list(_classes(modules))
    abstract = [cls for cls in classes if _is_abstract(cls)]
    interfaces = [
        cls
        for cls in abstract
        if not any(other is not cls and other in cls.__mro__ for other in abstract)
    ]
    return {
        interface: [
            cls for cls in classes if interface in cls.__mro__ and not _is_abstract(cls)
        ]
        for interface in interfaces
    }


def find_problems(
    app: Iterable[ModuleType],
    contracts: Iterable[ModuleType],
    exempt_interfaces: Mapping[type, str],
    exempt_implementations: Mapping[type, str],
) -> list[str]:
    """Return a message for everything that keeps the contract tests from being complete."""
    implementations = find_implementations(app)
    suites = _suites(contracts)
    registered = {
        (suite.interface, suite.implementation)
        for suite in suites
        if hasattr(suite, "interface") and hasattr(suite, "implementation")
    }
    return [
        *_incomplete_suites(suites),
        *_unregistered(
            implementations, registered, {*exempt_interfaces, *exempt_implementations}
        ),
        *_wrong_exemptions(
            implementations, registered, exempt_interfaces, exempt_implementations
        ),
    ]


def _unregistered(
    implementations: Mapping[type, Sequence[type]],
    registered: set[tuple[type, type]],
    exempt: set[type],
) -> Iterator[str]:
    for interface, classes in implementations.items():
        if Protocol in interface.__bases__ and interface not in exempt:
            yield (
                f"{_name(interface)} is a Protocol, whose implementations can't be found. "
                "Make it an abstract class, or add it to tests/contract/exemptions.py"
            )
        for cls in classes:
            if (interface, cls) not in registered and not exempt & {interface, cls}:
                yield (
                    f"{_name(cls)} implements {interface.__name__}, but no contract tests run "
                    f"against it. Add a `Test...` class with `implementation = {cls.__name__}` "
                    f"to the contract of {interface.__name__} in tests/contract/"
                )


def _incomplete_suites(suites: Iterable[type[Contract]]) -> Iterator[str]:
    for suite in suites:
        interface = getattr(suite, "interface", None)
        implementation = getattr(suite, "implementation", None)
        if interface is None or implementation is None:
            yield f"{_name(suite)} must set `interface` and `implementation`"
        elif interface not in implementation.__mro__:
            yield (
                f"{_name(suite)} registers {implementation.__name__}, "
                f"which doesn't implement {interface.__name__}"
            )
        if not {name for name in dir(suite) if name.startswith("test")} - _INHERITED_TESTS:
            yield f"{_name(suite)} has no tests"


def _wrong_exemptions(
    implementations: Mapping[type, Sequence[type]],
    registered: set[tuple[type, type]],
    exempt_interfaces: Mapping[type, str],
    exempt_implementations: Mapping[type, str],
) -> Iterator[str]:
    for interface, reason in exempt_interfaces.items():
        if interface not in implementations:
            yield f"{_name(interface)} is exempt, but is no interface"
        if any(interface is tested for tested, _ in registered):
            yield f"{_name(interface)} is exempt, but has contract tests"
        if not reason.strip():
            yield f"{_name(interface)} is exempt without a reason"
    concrete = {cls for classes in implementations.values() for cls in classes}
    for cls, reason in exempt_implementations.items():
        if cls not in concrete:
            yield f"{_name(cls)} is exempt, but implements no interface"
        if any(cls is tested for _, tested in registered):
            yield f"{_name(cls)} is exempt, but has contract tests"
        if not reason.strip():
            yield f"{_name(cls)} is exempt without a reason"


def _suites(modules: Iterable[ModuleType]) -> list[type[Contract]]:
    """The contract classes that pytest runs."""
    return [
        cls
        for module in modules
        for name, cls in vars(module).items()
        if name.startswith("Test") and isinstance(cls, type) and issubclass(cls, Contract)
    ]


def _classes(modules: Iterable[ModuleType]) -> Iterator[type]:
    """Every class defined in `modules`, also inside of other classes."""
    for module in modules:
        pending = [value for value in vars(module).values() if isinstance(value, type)]
        seen: set[type] = set()
        while pending:
            cls = pending.pop(0)
            if cls.__module__ == module.__name__ and cls not in seen:
                seen.add(cls)
                yield cls
                pending += [value for value in vars(cls).values() if isinstance(value, type)]


def _is_abstract(cls: type) -> bool:
    return inspect.isabstract(cls) or ABC in cls.__bases__ or Protocol in cls.__bases__


def _name(cls: type) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"
