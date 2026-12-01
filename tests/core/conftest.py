import json
from pathlib import Path

import pytest

from unihome.core.spec import DeviceSpec, parse_spec

FIXTURES = Path(__file__).parent / "fixtures"


def load_doc(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def load_spec(name: str) -> DeviceSpec:
    return parse_spec(load_doc(name))


@pytest.fixture
def doc():
    return load_doc


@pytest.fixture
def spec():
    return load_spec
