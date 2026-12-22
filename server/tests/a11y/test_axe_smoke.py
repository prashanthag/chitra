"""axe-core on the web app's main view."""
import pytest
from axe_playwright_python.sync_playwright import Axe

pytestmark = pytest.mark.a11y

SERIOUS = ("serious", "critical")


def serious_violations(page):
    results = Axe().run(page)
    return [(v["id"], v["impact"], len(v["nodes"]), v["help"])
            for v in results.response["violations"] if v["impact"] in SERIOUS]


@pytest.mark.req("REQ-WEB-013")
def test_photos_view_has_no_serious_axe_violations(web):
    assert serious_violations(web) == []
