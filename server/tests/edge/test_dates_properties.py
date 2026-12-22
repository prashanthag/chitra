"""Property tests: date parsing never raises, whatever bytes a file holds."""
from hypothesis import given, settings, strategies as st
import pytest

import app as chitra


@pytest.mark.req("REQ-META-003")
@settings(max_examples=500, deadline=None)
@given(st.one_of(st.text(), st.binary().map(lambda b: b.decode("latin-1")), st.none(), st.integers()))
def test_parse_never_raises(value):
    out = chitra.parse_exif_datetime(value)
    assert out is None or isinstance(out, float)
