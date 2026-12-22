"""People (face groups, manual tags) and search in the web app."""
import numpy as np
import pytest

pytestmark = pytest.mark.e2e


def seed_faces(server):
    e = np.eye(4, dtype=np.float32)
    server.db("""CREATE TABLE IF NOT EXISTS faces (id INTEGER PRIMARY KEY AUTOINCREMENT, media_id TEXT NOT NULL,
                 bbox TEXT NOT NULL, score REAL, embedding BLOB NOT NULL, cluster_id INTEGER NULL)""")
    server.db("""CREATE TABLE IF NOT EXISTS clusters (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
                 count INTEGER DEFAULT 0, rep_face_id INTEGER NULL, centroid BLOB)""")
    server.db("INSERT INTO faces (id, media_id, bbox, score, embedding, cluster_id) VALUES "
              "(1, ?, '5,5,40,40', 0.9, ?, 1), (2, ?, '5,5,40,40', 0.9, ?, 2)",
              (server.id("beach.jpg"), e[0].tobytes(), server.id("party.jpg"), e[1].tobytes()))
    server.db("INSERT INTO clusters (id, name, count, rep_face_id) VALUES (1, 'Ana', 1, 1), (2, NULL, 1, 2)")


@pytest.mark.req("REQ-WEB-011", "REQ-PEOPLE-002")
def test_naming_a_group_and_merging_into_an_existing_name(web):
    seed_faces(web.server)
    replies = iter(["ana"])
    confirms = []
    web.on("dialog", lambda d: d.accept(next(replies)) if d.type == "prompt" else (confirms.append(d.message), d.accept()))
    web.click('#nav .item[data-view="people"]')
    web.wait_for_selector("#cards .card")
    assert web.locator("#cards .card .nm").all_inner_texts() == ["Ana", "Unnamed"]
    web.locator("#cards .card", has_text="Unnamed").click()
    web.wait_for_selector("#toast.on:has-text('Merged into')")
    assert confirms and "already exists" in confirms[0]
    web.click('#nav .item[data-view="people"]')
    web.wait_for_selector("#cards .card")
    assert web.locator("#cards .card .nm").all_inner_texts() == ["Ana"]


@pytest.mark.req("REQ-WEB-011", "REQ-PEOPLE-005")
def test_person_tag_popup_shows_existing_tags(web):
    web.locator("#grid .tile").first.click()
    web.click("#vTag")
    web.fill("#newPerson", "Ravi")
    web.click("#tagpop .newrow button")
    web.wait_for_selector("#tagList .prow:has-text('Ravi') .chk:has-text('✓')")
    web.reload()
    web.wait_for_selector("#grid .tile")
    web.locator("#grid .tile").first.click()
    web.click("#vTag")
    web.wait_for_selector("#tagList .prow:has-text('Ravi')")
    assert web.locator("#tagList .prow:has-text('Ravi') .chk").inner_text() == "✓"


@pytest.mark.req("REQ-WEB-007")
def test_filename_search_without_a_smart_index(web):
    web.click('#nav .item[data-view="search"]')
    web.fill("#searchInput", "beach")
    web.wait_for_selector("#grid .tile")
    assert web.locator("#grid .tile").count() == 1
    assert "filename match" in web.locator("#status").inner_text()
    web.fill("#searchInput", "zzz-nothing")
    web.wait_for_selector("#status:has-text('No matches')")
