"""Tiny voluptuous stand-in for offline tests (schemas are built, not enforced)."""
from typing import Any


class Marker:
    def __init__(self, key: Any, default: Any = None, **kw: Any) -> None:
        self.key = key
        self.default = default

    def __hash__(self) -> int:
        return hash(self.key)

    def __eq__(self, other: Any) -> bool:
        return getattr(other, "key", other) == self.key


class Required(Marker):
    pass


class Optional(Marker):
    pass


class Schema:
    def __init__(self, schema: Any, **kw: Any) -> None:
        self.schema = schema

    def __call__(self, data: Any) -> Any:
        return data

    def extend(self, other: Any) -> "Schema":
        return Schema({**self.schema, **other})


def In(container: Any) -> Any:
    return ("In", tuple(container))


class Invalid(Exception):
    pass


def Any(*validators: Any) -> Any:  # noqa: N802 - voluptuous API name
    return ("Any", validators)
