"""Domain errors of the admin config API."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ConfigProblem:
    """Why one setting of a config write was refused. Never contains the refused value."""

    #: Section and keys, e.g. `("storage", "s3", "bucket")`.
    path: tuple[str, ...]
    message: str


class InvalidConfigError(Exception):
    """Raised when a config write is refused. Nothing of it was saved."""

    def __init__(self, problems: list[ConfigProblem]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{'.'.join(p.path)}: {p.message}" for p in problems))


class ConfigNotSavedError(Exception):
    """Raised when a valid change could not be recorded in the audit log or stored."""

    def __init__(self, section: str, saved: list[str]) -> None:
        self.section = section
        #: Sections of the same request that had already been saved.
        self.saved = saved
        super().__init__(f"The section {section!r} could not be saved")
