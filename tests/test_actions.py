import pytest

from phonectl.actions import tap_located, to_px
from phonectl.models import BBox
from phonectl.perceive.base import LocateError
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.tree import TreePerceiver
from tests.conftest import FakeDriver


def test_to_px():
    assert to_px(BBox(x=0.5, y=0.5, w=0, h=0), 402, 874) == (201, 437)


def test_tap_located_hits_and_taps(fake_driver):
    chain = PerceiveChain([TreePerceiver()])
    res = tap_located(fake_driver, chain, "fake-1", "Add To Cart")
    assert res.source == "tree"
    assert len(fake_driver.taps) == 1
    x, y, norm = fake_driver.taps[0]
    assert norm is True and abs(x - 0.4975) < 0.01


def test_guarded_tap_no_touch_on_miss(fake_driver):
    chain = PerceiveChain([TreePerceiver()])
    with pytest.raises(LocateError):
        tap_located(fake_driver, chain, "fake-1", "definitely-not-there")
    assert fake_driver.taps == []
