#!/usr/bin/env python3
"""Mutation testing of the server's core logic with mutmut, and the score.

Writes server/cache/qa/mutation-summary.json: killed/survived/total, the
score over killed+survived (timeouts and suspicious count as killed, as
mutmut does; "no tests" mutants are listed separately because they mean a
function no test reaches), and the surviving mutants by function.
Exit status 1 when the score is below MIN_SCORE (default 80).
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
MUTMUT = str(SERVER / ".venv/bin/mutmut")
OUT = SERVER / "cache/qa"
MIN_SCORE = float(os.environ.get("MIN_SCORE", "80"))

# The core logic mutation testing is scored on: parsing, hashing, the
# permission and visibility rules, filing, ranges, input validation,
# deletion, GPU selection and face clustering. Left out: functions every
# test runs through (db, init_db: each mutant would re-run the whole suite)
# and decorated functions (route handlers, lru_cache), which mutmut skips.
CORE = {
    "app": ["parse_exif_datetime", "_xmp_taken_at", "_dms_to_dd", "_clean_exif_str", "quick_hash",
            "quick_hash_file", "snap_thumb_size", "thumb_path_for", "invalidate_thumbs", "_is_placeholder_file",
            "_fmt_shutter", "_exposure_info", "_video_info", "_video_meta", "extract_exif", "classify", "make_id",
            "_clean_dirname", "camera_dir_name", "organized_dir", "_free_dest", "_camera_label",
            "passport_crop_box", "_hash_password", "_check_password", "_member_blocked", "_can_see",
            "visible_clause", "_album_member_clause", "_visible_ids", "_find_duplicate", "serve_with_range",
            "_int_arg", "_float_arg", "_json_obj", "_str_field", "_edit_factor", "_loggable_path",
            "_session_token", "_forget_media", "_stream_size", "_ensure_base_thumb", "ensure_thumb",
            "make_photo_thumb", "_thumb_brightness", "_merge_clusters", "_cluster_face", "_album_row",
            "_touches_locked", "_batch_ids", "_library_file", "_download_name", "_send_as_jpeg"],
    "gpu": ["_drop_vf", "describe", "thumb_decode_args", "thumb_scale_vf", "transcode_args", "torch_device",
            "onnx_providers", "describe_onnx"],
    "face_indexer": ["_centroids", "cluster", "merge_clusters", "assign_new", "ensure_schema", "load_image",
                     "_fix_nested_model_dir"],
}
CORE_GLOBS = [f"{mod}.x_{fn}__mutmut_*" for mod, fns in CORE.items() for fn in fns]


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "GPU_BACKEND": "cpu", "LOG_REQUESTS": "0"}
    workers = os.environ.get("MUTMUT_WORKERS", str(max(2, (os.cpu_count() or 4) // 2)))
    select = sys.argv[1:] or CORE_GLOBS   # or mutant name globs, e.g. "app.x_parse_exif_datetime*"
    subprocess.run([MUTMUT, "run", "--max-children", workers, *select], cwd=SERVER, env=env)
    res = subprocess.run([MUTMUT, "results", "--all", "true"], cwd=SERVER, env=env,
                         capture_output=True, text=True)
    status = Counter()
    survivors: dict[str, list[str]] = {}
    no_tests: dict[str, list[str]] = {}
    for line in res.stdout.splitlines():
        m = re.match(r"\s*([\w.]+__mutmut_\d+):\s*(.+)$", line)
        if not m:
            continue
        name, st = m.group(1), m.group(2).strip()
        if not any(fnmatch.fnmatchcase(name, g) for g in select):
            continue                     # a mutant outside this run (an earlier, wider run)
        status[st] += 1
        func = name.rsplit("__mutmut_", 1)[0]
        if st == "survived":
            survivors.setdefault(func, []).append(name)
        elif st == "no tests":
            no_tests.setdefault(func, []).append(name)
    killed = status["killed"] + status["timeout"] + status["suspicious"]
    survived = status["survived"]
    score = round(100 * killed / (killed + survived), 1) if killed + survived else None
    summary = {"score": score, "killed": killed, "survived": survived, "no_tests": status["no tests"],
               "skipped": status["skipped"], "by_status": dict(status),
               "survivors": survivors, "no_tests_by_function": no_tests}
    (OUT / "mutation-summary.json").write_text(json.dumps(summary, indent=1))
    print(f"mutation score {score}%  killed {killed}  survived {survived}  no tests {status['no tests']}")
    return 0 if score is not None and score >= MIN_SCORE else 1


if __name__ == "__main__":
    sys.exit(main())
