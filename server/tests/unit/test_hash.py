"""quick_hash: the de-duplication fingerprint shared with the phone apps."""
import hashlib
import io
import struct
from pathlib import Path

import pytest

import app as chitra
import support

KB = 1024


def reference(data: bytes) -> str:
    """The documented formula, written independently of app.py."""
    size = len(data)
    h = hashlib.sha256(struct.pack(">Q", size))
    h.update(data[:256 * KB])
    if size > 256 * KB:
        start = max(256 * KB, size - 64 * KB)
        h.update(data[start:start + 64 * KB])
    return h.hexdigest()


def blob(n: int) -> bytes:
    return bytes((i * 31 + (i >> 8) * 7) & 0xFF for i in range(n))


@pytest.mark.req("REQ-HASH-001")
@pytest.mark.parametrize("n", [0, 1, 64 * KB - 1, 64 * KB, 256 * KB - 1, 256 * KB, 256 * KB + 1,
                               256 * KB + 10, 300 * KB, 320 * KB - 1, 320 * KB, 320 * KB + 1, 3 * 1024 * KB])
def test_matches_the_documented_formula_at_every_boundary(n):
    data = blob(n)
    assert chitra.quick_hash(io.BytesIO(data), n) == reference(data)


@pytest.mark.req("REQ-HASH-001")
def test_known_vectors_shared_with_the_phone_apps():
    """The same vectors the Android and iOS tests pin (ContentHashTest)."""
    small = b"hello chitra"
    assert chitra.quick_hash(io.BytesIO(small), len(small)) == reference(small)
    big = bytes(i % 251 for i in range(3 * 1024 * 1024))
    assert chitra.quick_hash(io.BytesIO(big), len(big)) == reference(big)


@pytest.mark.req("REQ-HASH-001")
def test_stream_position_is_restored():
    f = io.BytesIO(blob(400 * KB))
    f.seek(12345)
    chitra.quick_hash(f, 400 * KB)
    assert f.tell() == 12345


@pytest.mark.req("REQ-HASH-001")
def test_size_is_part_of_the_hash():
    data = blob(10)
    assert chitra.quick_hash(io.BytesIO(data), 10) != chitra.quick_hash(io.BytesIO(data), 11)


@pytest.mark.req("REQ-HASH-001")
def test_middle_bytes_beyond_head_and_tail_are_not_read():
    """Documented trade-off: only the head and the tail are hashed."""
    a = bytearray(blob(1024 * KB))
    b = bytearray(a)
    b[500 * KB] ^= 0xFF
    assert chitra.quick_hash(io.BytesIO(bytes(a)), len(a)) == chitra.quick_hash(io.BytesIO(bytes(b)), len(b))
    b[1024 * KB - 1] ^= 0xFF
    assert chitra.quick_hash(io.BytesIO(bytes(a)), len(a)) != chitra.quick_hash(io.BytesIO(bytes(b)), len(b))


@pytest.mark.req("REQ-HASH-001")
def test_file_variant(tmp_path):
    p = tmp_path / "f.bin"
    p.write_bytes(blob(700 * KB))
    assert chitra.quick_hash_file(p) == reference(p.read_bytes())
    assert chitra.quick_hash_file(tmp_path / "missing") is None


VECTOR_SIZES = [0, 1, 12, 65535, 65536, 262143, 262144, 262145, 262154, 300000, 327679, 327680, 327681,
                1048576, 3145728]
VECTORS = support.repo_root() / "contracts" / "hash_vectors.json"


def vector_bytes(n: int) -> bytes:
    """Deterministic content every platform can rebuild: byte i = (i*31 + i//256*7) % 256."""
    return bytes((i * 31 + (i >> 8) * 7) & 0xFF for i in range(n))


@pytest.mark.req("REQ-HASH-001", "REQ-AND-033", "REQ-IOS-011")
def test_shared_vectors_file_is_current():
    """contracts/hash_vectors.json is what the Android and iOS tests check
    their ContentHash against; it must be what the server computes."""
    import json
    import os
    want = {"pattern": "byte[i] = (i*31 + (i>>8)*7) & 0xFF",
            "vectors": [{"size": n, "hash": chitra.quick_hash(io.BytesIO(vector_bytes(n)), n)} for n in VECTOR_SIZES]}
    if os.environ.get("UPDATE_CONTRACTS") == "1" or not VECTORS.exists():
        VECTORS.parent.mkdir(exist_ok=True)
        VECTORS.write_text(json.dumps(want, indent=1) + "\n")
    assert json.loads(VECTORS.read_text()) == want
