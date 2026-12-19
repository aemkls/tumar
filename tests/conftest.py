import pytest

from tumar import events
from tumar.config import settings


@pytest.fixture(autouse=True)
def _isolate():
    settings.fixed_rate = "150000"
    events.reset()
    yield
    events.reset()
