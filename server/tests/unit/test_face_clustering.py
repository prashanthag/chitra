"""face_indexer's clustering, incremental assignment and merge, on synthetic
embeddings (no model needed): what the People tab is built from."""
import sqlite3

import numpy as np
import pytest

import face_indexer as fi

DIM = 512
rng = np.random.default_rng(1234)


def unit(v):
    return v / np.linalg.norm(v)


def person():
    return unit(rng.normal(size=DIM))


def near(center, dist):
    """A unit vector at (about) cosine distance `dist` from center."""
    ortho = unit(rng.normal(size=DIM) - center * (rng.normal(size=DIM) @ center))
    ortho = unit(ortho - center * (ortho @ center))
    cos = 1 - dist
    return unit(center * cos + ortho * np.sqrt(max(0.0, 1 - cos * cos)))


@pytest.fixture
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "faces.db")
    fi.ensure_schema(c)
    yield c
    c.close()


def add_faces(conn, vectors, media="m", score=0.9, bbox="0,0,100,100", cluster_id=None):
    ids = []
    for i, v in enumerate(vectors):
        cur = conn.execute("INSERT INTO faces (media_id, bbox, score, embedding, cluster_id) VALUES (?,?,?,?,?)",
                           (f"{media}{i}", bbox, score, np.asarray(v, np.float32).tobytes(), cluster_id))
        ids.append(cur.lastrowid)
    conn.commit()
    return ids


def groups(conn):
    """{cluster_id: set(face ids)} plus names."""
    out = {}
    for fid, cid in conn.execute("SELECT id, cluster_id FROM faces WHERE cluster_id IS NOT NULL"):
        out.setdefault(cid, set()).add(fid)
    names = dict(conn.execute("SELECT id, name FROM clusters"))
    return out, names


@pytest.mark.req("REQ-FACE-002")
def test_two_people_stay_two_groups(conn):
    a, b = person(), person()
    fa = add_faces(conn, [near(a, 0.05) for _ in range(6)], "a")
    fb = add_faces(conn, [near(b, 0.05) for _ in range(5)], "b")
    fi.cluster(conn)
    g, _ = groups(conn)
    assert sorted(map(sorted, g.values())) == sorted([sorted(fa), sorted(fb)])
    counts = dict(conn.execute("SELECT id, count FROM clusters"))
    assert sorted(counts.values()) == [5, 6]


@pytest.mark.req("REQ-FACE-002")
def test_weak_and_tiny_faces_are_ignored(conn):
    a = person()
    good = add_faces(conn, [near(a, 0.05) for _ in range(4)], "a")
    weak = add_faces(conn, [near(a, 0.05)], "w", score=0.5)
    tiny = add_faces(conn, [near(a, 0.05)], "t", bbox="10,10,40,40")
    broken = add_faces(conn, [near(a, 0.05)], "x", bbox="not,a,box")
    fi.cluster(conn)
    g, _ = groups(conn)
    assert list(g.values()) == [set(good)]
    assert not set(weak + tiny + broken) & set().union(*g.values())


@pytest.mark.req("REQ-FACE-002")
def test_leftover_face_joins_only_when_close_enough(conn, monkeypatch):
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.40")
    a = person()
    core = add_faces(conn, [near(a, 0.03) for _ in range(5)], "a")
    loose = add_faces(conn, [near(a, 0.33)], "l")           # too far for a core, close to the group
    stranger = add_faces(conn, [person()], "s")
    fi.cluster(conn)
    g, _ = groups(conn)
    assert list(g.values()) == [set(core + loose)]
    assert stranger[0] not in set().union(*g.values())


@pytest.mark.req("REQ-FACE-002")
def test_no_faces_or_no_cores_leaves_nothing_named(conn):
    fi.cluster(conn)                                          # empty table: no error
    add_faces(conn, [person() for _ in range(4)], "r")       # four strangers: no dense core
    fi.cluster(conn)
    assert conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0] == 0


@pytest.mark.req("REQ-FACE-003")
def test_names_survive_reclustering(conn):
    a, b = person(), person()
    fa = add_faces(conn, [near(a, 0.05) for _ in range(5)], "a")
    add_faces(conn, [near(b, 0.05) for _ in range(5)], "b")
    fi.cluster(conn)
    cid_a = conn.execute("SELECT cluster_id FROM faces WHERE id = ?", (fa[0],)).fetchone()[0]
    conn.execute("UPDATE clusters SET name = 'Ana' WHERE id = ?", (cid_a,))
    conn.commit()
    add_faces(conn, [near(a, 0.05) for _ in range(3)], "a2")   # more photos of Ana
    fi.cluster(conn)
    g, names = groups(conn)
    named = [cid for cid, n in names.items() if n == "Ana"]
    assert len(named) == 1                                   # a name lands on one group only
    assert set(fa) <= g[named[0]] and len(g[named[0]]) == 8
    assert sorted(n for n in names.values() if n) == ["Ana"]


@pytest.mark.req("REQ-FACE-003")
def test_a_merge_the_user_made_survives_reclustering(conn):
    """Two looks of one person cluster apart; the user merged them under one
    name; a later re-cluster must not split them again."""
    look1, look2 = person(), person()
    f1 = add_faces(conn, [near(look1, 0.05) for _ in range(5)], "x")
    f2 = add_faces(conn, [near(look2, 0.05) for _ in range(4)], "y")
    fi.cluster(conn)
    c1 = conn.execute("SELECT cluster_id FROM faces WHERE id = ?", (f1[0],)).fetchone()[0]
    c2 = conn.execute("SELECT cluster_id FROM faces WHERE id = ?", (f2[0],)).fetchone()[0]
    assert c1 != c2
    fi.merge_clusters(conn, c2, c1)
    conn.execute("UPDATE clusters SET name = 'Ravi' WHERE id = ?", (c1,))
    conn.commit()
    fi.cluster(conn)
    g, names = groups(conn)
    assert list(names.values()) == ["Ravi"]
    assert list(g.values()) == [set(f1 + f2)]


@pytest.mark.req("REQ-FACE-004")
def test_incremental_assignment_files_new_faces_and_leaves_strangers(conn, monkeypatch):
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.40")
    a, b = person(), person()
    add_faces(conn, [near(a, 0.05) for _ in range(5)], "a")
    add_faces(conn, [near(b, 0.05) for _ in range(5)], "b")
    fi.cluster(conn)
    new_a = add_faces(conn, [near(a, 0.1) for _ in range(2)], "na")
    stranger = add_faces(conn, [person()], "s")
    weak = add_faces(conn, [near(a, 0.1)], "w", score=0.3)
    assert fi.assign_new(conn) == 2
    cid = {r[0]: r[1] for r in conn.execute("SELECT id, cluster_id FROM faces")}
    ca = cid[conn.execute("SELECT id FROM faces WHERE media_id = 'a0'").fetchone()[0]]
    assert cid[new_a[0]] == cid[new_a[1]] == ca
    assert cid[stranger[0]] is None and cid[weak[0]] is None
    assert dict(conn.execute("SELECT id, count FROM clusters"))[ca] == 7


@pytest.mark.req("REQ-FACE-004")
def test_incremental_assignment_without_people_does_nothing(conn):
    add_faces(conn, [person()], "s")
    assert fi.assign_new(conn) == 0


@pytest.mark.req("REQ-PEOPLE-003")
def test_merge_recomputes_count_cover_and_centroid(conn):
    a, b = person(), person()
    fa = add_faces(conn, [near(a, 0.02) for _ in range(2)], "a", score=0.7, cluster_id=1)
    fb = add_faces(conn, [near(b, 0.02)], "b", score=0.99, cluster_id=2)
    conn.executemany("INSERT INTO clusters (id, name, count, rep_face_id) VALUES (?,?,?,?)",
                     [(1, "Ana", 2, fa[0]), (2, None, 1, fb[0])])
    fi.merge_clusters(conn, 2, 1)
    count, rep, cent = conn.execute("SELECT count, rep_face_id, centroid FROM clusters WHERE id = 1").fetchone()
    assert (count, rep) == (3, fb[0])
    c = np.frombuffer(cent, np.float32)
    assert np.linalg.norm(c) == pytest.approx(1.0, abs=1e-5)
    assert c @ a > c @ b                                     # two faces pull towards a
    assert conn.execute("SELECT COUNT(*) FROM clusters WHERE id = 2").fetchone()[0] == 0


@pytest.mark.req("REQ-FACE-001")
def test_schema_is_idempotent_and_upgrades_old_tables(tmp_path):
    c = sqlite3.connect(tmp_path / "old.db")
    c.execute("CREATE TABLE clusters (id INTEGER PRIMARY KEY, name TEXT, count INTEGER, rep_face_id INTEGER)")
    fi.ensure_schema(c)
    fi.ensure_schema(c)
    cols = {r[1] for r in c.execute("PRAGMA table_info(clusters)")}
    assert "centroid" in cols
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"faces", "clusters", "face_state", "face_meta"} <= tables


@pytest.mark.req("REQ-FACE-001")
def test_load_image_is_exif_rotated_and_downscaled(tmp_path):
    import support
    p = support.jpeg(tmp_path / "big.jpg", size=(2600, 1300), orientation=6)
    arr, sx, sy = fi.load_image(p)
    assert arr.shape == (1280, 640, 3)                       # portrait after rotation, max edge 1280
    assert (sx, sy) == (2600 / 1280, 1300 / 640)             # back to full-size coordinates
    assert fi.load_image(tmp_path / "missing.jpg") is None


@pytest.mark.req("REQ-FACE-001")
def test_nested_model_dir_is_flattened(tmp_path, monkeypatch):
    monkeypatch.setattr(fi.Path, "home", lambda: tmp_path)
    nested = tmp_path / ".insightface/models/antelopev2/antelopev2"
    nested.mkdir(parents=True)
    (nested / "a.onnx").write_bytes(b"1")
    fi._fix_nested_model_dir("antelopev2")
    assert (tmp_path / ".insightface/models/antelopev2/a.onnx").exists() and not nested.exists()
    fi._fix_nested_model_dir("antelopev2")                  # already flat: no-op


# ---- pinned by mutation testing: each test below kills mutants that the
# ---- tests above let survive (see docs/testing/report.md).

def cluster_of(conn, face_id):
    return conn.execute("SELECT cluster_id FROM faces WHERE id = ?", (face_id,)).fetchone()[0]


@pytest.mark.req("REQ-FACE-002")
def test_core_radius_comes_from_FACE_CORE_EPS(conn, monkeypatch):
    a = person()
    add_faces(conn, [near(a, 0.05) for _ in range(5)], "a")          # one person, pairwise ~0.1 apart
    monkeypatch.setenv("FACE_CORE_EPS", "0.01")                      # tighter than any pair: no group
    fi.cluster(conn)
    tight = conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0]
    monkeypatch.setenv("FACE_CORE_EPS", "0.25")
    fi.cluster(conn)
    assert (tight, conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0]) == (0, 1)


@pytest.mark.req("REQ-FACE-002")
def test_a_loose_spread_of_faces_forms_no_person_by_default(conn, monkeypatch):
    monkeypatch.delenv("FACE_CORE_EPS", raising=False)
    a = person()
    add_faces(conn, [near(a, 0.2) for _ in range(6)], "a")           # one person, pairwise ~0.36 apart
    fi.cluster(conn)
    assert conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0] == 0   # beyond the tight core radius
    fi.cluster(conn, core_eps=0.5)                                   # a loose radius would chain them
    assert conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0] == 1


@pytest.mark.req("REQ-FACE-002")
def test_leftover_face_obeys_FACE_ASSIGN_MAX(conn, monkeypatch):
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.20")
    a = person()
    core = add_faces(conn, [near(a, 0.03) for _ in range(5)], "a")
    loose = add_faces(conn, [near(a, 0.33)], "l")           # joins at the default 0.40, not at 0.20
    fi.cluster(conn)
    g, _ = groups(conn)
    assert list(g.values()) == [set(core)] and cluster_of(conn, loose[0]) is None


@pytest.mark.req("REQ-FACE-002")
def test_leftover_face_is_measured_against_normalised_group_centres(conn, monkeypatch):
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.40")
    a, b = person(), person()
    core = add_faces(conn, [near(a, 0.03) for _ in range(5)], "a")
    add_faces(conn, [near(b, 0.03) for _ in range(5)], "b")
    loose = add_faces(conn, [near(a, 0.37)], "l")           # just inside 0.40 of a's centre
    fi.cluster(conn)
    assert cluster_of(conn, loose[0]) == cluster_of(conn, core[0])


@pytest.mark.req("REQ-FACE-002")
def test_two_looks_of_one_person_merge_by_cosine_distance(conn):
    a = person()
    look2 = near(a, 0.30)                                   # separate tight cores, same person
    f1 = add_faces(conn, [near(a, 0.02) for _ in range(5)], "x")
    f2 = add_faces(conn, [near(look2, 0.02) for _ in range(5)], "y")
    fi.cluster(conn)
    g, _ = groups(conn)
    assert list(g.values()) == [set(f1 + f2)]


@pytest.mark.req("REQ-FACE-002")
@pytest.mark.parametrize("bbox, kept", [("10,10,70,70", True),       # exactly 60 px: kept
                                        ("0,50,100,90", False),      # wide but only 40 px tall
                                        ("50,0,90,100", False)])     # tall but only 40 px wide
def test_minimum_face_edge_is_60_px_on_both_axes(conn, bbox, kept):
    a = person()
    core = add_faces(conn, [near(a, 0.03) for _ in range(4)], "a")
    probe = add_faces(conn, [near(a, 0.03)], "p", bbox=bbox)
    fi.cluster(conn)
    assert (cluster_of(conn, probe[0]) is not None) == kept
    assert cluster_of(conn, core[0]) is not None


@pytest.mark.req("REQ-FACE-002", "REQ-PEOPLE-001")
def test_the_best_scoring_face_is_the_cover(conn):
    a = person()
    ids = [add_faces(conn, [near(a, 0.03)], f"a{i}", score=s)[0] for i, s in enumerate([0.7, 0.8, 0.99, 0.75, 0.9])]
    fi.cluster(conn)
    assert conn.execute("SELECT rep_face_id FROM clusters").fetchone()[0] == ids[2]


@pytest.mark.req("REQ-FACE-004")
def test_incremental_assignment_compares_directions_not_lengths(conn, monkeypatch):
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.40")
    a, b = person(), person()
    for cid, centre in ((1, a), (2, b)):                   # stored centres that are not unit length
        conn.execute("INSERT INTO clusters (id, count, centroid) VALUES (?, 1, ?)",
                     (cid, (3 * centre).astype(np.float32).tobytes()))
    close = add_faces(conn, [5 * near(a, 0.30)], "c")      # embeddings that are not unit length
    far = add_faces(conn, [5 * near(a, 0.70)], "f")
    assert fi.assign_new(conn) == 1
    assert cluster_of(conn, close[0]) == 1 and cluster_of(conn, far[0]) is None


@pytest.mark.req("REQ-FACE-004")
def test_incremental_assignment_counts_nothing_when_only_small_faces_are_new(conn, monkeypatch):
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.40")
    a = person()
    add_faces(conn, [near(a, 0.03) for _ in range(5)], "a")
    fi.cluster(conn)
    small = add_faces(conn, [near(a, 0.05)], "s", bbox="100,100,150,150")
    assert fi.assign_new(conn) == 0 and cluster_of(conn, small[0]) is None


@pytest.mark.req("REQ-FACE-004")
def test_incremental_assignment_threshold_comes_from_FACE_ASSIGN_MAX(conn, monkeypatch):
    a = person()
    add_faces(conn, [near(a, 0.03) for _ in range(5)], "a")
    fi.cluster(conn)
    new = add_faces(conn, [near(a, 0.10)], "n")
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.05")
    assert fi.assign_new(conn) == 0 and cluster_of(conn, new[0]) is None


@pytest.mark.req("REQ-PEOPLE-003")
def test_merge_is_saved_and_keeps_the_best_face_as_cover(conn, tmp_path):
    a = person()
    best = add_faces(conn, [near(a, 0.02)], "b", score=0.99, cluster_id=2)       # lowest id, best score
    fa = add_faces(conn, [near(a, 0.02) for _ in range(2)], "a", score=0.7, cluster_id=1)
    conn.executemany("INSERT INTO clusters (id, name, count, rep_face_id) VALUES (?,?,?,?)",
                     [(1, "Ana", 2, fa[0]), (2, None, 1, best[0])])
    conn.commit()
    fi.merge_clusters(conn, 2, 1)
    other = sqlite3.connect(tmp_path / "faces.db")          # what another process sees
    try:
        assert other.execute("SELECT count, rep_face_id FROM clusters WHERE id = 1").fetchone() == (3, best[0])
    finally:
        other.close()


@pytest.mark.req("REQ-FACE-001")
def test_load_image_gives_three_channels_for_grey_photos(tmp_path):
    from PIL import Image
    p = tmp_path / "grey.jpg"
    Image.new("L", (80, 60), 128).save(p)
    assert fi.load_image(p)[0].shape == (60, 80, 3)


@pytest.mark.req("REQ-FACE-001")
def test_nested_model_dir_is_left_alone_when_the_models_are_already_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr(fi.Path, "home", lambda: tmp_path)
    root = tmp_path / ".insightface/models/antelopev2"
    nested = root / "antelopev2"
    nested.mkdir(parents=True)
    (root / "a.onnx").write_bytes(b"1")
    (nested / "b.onnx").write_bytes(b"2")
    fi._fix_nested_model_dir("antelopev2")
    assert (nested / "b.onnx").exists() and not (root / "b.onnx").exists()


@pytest.mark.req("REQ-FACE-004")
@pytest.mark.parametrize("bbox, joins", [("10,10,70,70", True), ("0,50,100,90", False), ("50,0,90,100", False)])
def test_incremental_assignment_needs_a_60_px_face_on_both_axes(conn, monkeypatch, bbox, joins):
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.40")
    a = person()
    add_faces(conn, [near(a, 0.03) for _ in range(5)], "a")
    fi.cluster(conn)
    new = add_faces(conn, [near(a, 0.05)], "n", bbox=bbox)
    assert fi.assign_new(conn) == int(joins)
    assert (cluster_of(conn, new[0]) is not None) == joins


@pytest.mark.req("REQ-FACE-002")
def test_three_close_faces_are_enough_for_a_person(conn):
    a = person()
    three = add_faces(conn, [near(a, 0.03) for _ in range(3)], "a")
    fi.cluster(conn)
    g, _ = groups(conn)
    assert list(g.values()) == [set(three)]


@pytest.mark.req("REQ-FACE-003")
def test_a_named_group_whose_faces_are_gone_does_not_block_reclustering(conn):
    conn.execute("INSERT INTO clusters (id, name, count) VALUES (9, 'Gone', 0)")   # all its photos deleted
    conn.commit()
    a = person()
    faces = add_faces(conn, [near(a, 0.03) for _ in range(4)], "a")
    fi.cluster(conn)
    g, names = groups(conn)
    assert list(g.values()) == [set(faces)] and "Gone" not in names.values()


@pytest.mark.req("REQ-PEOPLE-003")
def test_merging_an_empty_group_only_removes_it(conn):
    a = person()
    fa = add_faces(conn, [near(a, 0.02) for _ in range(2)], "a", cluster_id=1)
    conn.executemany("INSERT INTO clusters (id, name, count, rep_face_id) VALUES (?,?,?,?)",
                     [(1, "Ana", 2, fa[0]), (2, None, 0, None), (3, None, 0, None)])
    conn.commit()
    fi.merge_clusters(conn, 3, 2)                      # both empty: nothing to recount
    assert [r[0] for r in conn.execute("SELECT id FROM clusters ORDER BY id")] == [1, 2]
    assert conn.execute("SELECT count, rep_face_id FROM clusters WHERE id = 1").fetchone() == (2, fa[0])


@pytest.mark.req("REQ-FACE-004")
def test_incremental_assignment_skips_faces_with_a_broken_box(conn, monkeypatch):
    monkeypatch.setenv("FACE_ASSIGN_MAX", "0.40")
    a = person()
    add_faces(conn, [near(a, 0.03) for _ in range(5)], "a")
    fi.cluster(conn)
    broken = add_faces(conn, [near(a, 0.05)], "x", bbox="not,a,box")
    good = add_faces(conn, [near(a, 0.05)], "g")
    assert fi.assign_new(conn) == 1
    assert cluster_of(conn, broken[0]) is None and cluster_of(conn, good[0]) is not None
