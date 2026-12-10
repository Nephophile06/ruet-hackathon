"""Pytest fixtures for the Night Watch suite."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.support import LiveService  # noqa: E402


@pytest.fixture()
def service():
    live = LiveService()
    try:
        yield live
    finally:
        live.close()


@pytest.fixture()
def client(service):
    return service
