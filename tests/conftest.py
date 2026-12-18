"""Tests must never write into the user's own settings, memory or run history."""

import os
import tempfile

import pytest

_HOME = tempfile.mkdtemp(prefix="skydive-tests-")
os.environ["XDG_CONFIG_HOME"] = f"{_HOME}/config"
os.environ["XDG_DATA_HOME"] = f"{_HOME}/data"


@pytest.fixture(scope="session", autouse=True)
def _clean_up():
    yield
    import shutil

    shutil.rmtree(_HOME, ignore_errors=True)
