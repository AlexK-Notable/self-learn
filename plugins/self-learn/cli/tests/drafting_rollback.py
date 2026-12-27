"""Opt legacy drafting contracts into the rollback without changing suite defaults."""
import pytest

from self_learn import settings


@pytest.fixture
def drafting_enabled():
    with settings.override("worker.enabled", True):
        yield


@pytest.fixture(autouse=True)
def drafting_suite():
    """Imported by suites exercising the enabled worker throughout."""
    with settings.override("worker.enabled", True):
        yield
