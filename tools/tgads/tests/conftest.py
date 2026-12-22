"""Общие фикстуры: браузер из .browsers внутри репо, фейковый кабинет, home с profile/."""
import os
from pathlib import Path

import pytest

os.environ.setdefault(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path(__file__).resolve().parent.parent / ".browsers"),
)

from tests.fake_cabinet import FakeCabinet  # noqa: E402


@pytest.fixture
def cab():
    c = FakeCabinet()
    c.start()
    try:
        yield c
    finally:
        c.stop()


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / "profile").mkdir(parents=True)
    return str(h)
