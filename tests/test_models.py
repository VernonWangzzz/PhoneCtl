import pydantic
import pytest

from phonectl.models import BBox, LocateResult, Observation


def test_bbox_center_and_bounds():
    b = BBox(x=0.1, y=0.2, w=0.3, h=0.4)
    assert 0 <= b.x + b.w <= 1
    assert b.cx == pytest.approx(0.25)
    assert b.cy == pytest.approx(0.4)


def test_bbox_rejects_out_of_range():
    with pytest.raises(pydantic.ValidationError):
        BBox(x=0.9, y=0, w=0.5, h=0)


def test_locate_requires_known_source():
    with pytest.raises(pydantic.ValidationError):
        LocateResult(text="a", bbox=BBox(x=0, y=0, w=1, h=1), source="bogus")


def test_observation_empty_ok():
    o = Observation(device_id="d1")
    assert o.nodes == [] and o.width is None
