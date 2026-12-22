#!/usr/bin/env python3
"""Run every test category of the repo and print one summary.

    make test-all                 # everything this machine can run
    make test-all ONLY=unit,edge  # a subset
    SKIP=android-e2e make test-all

Categories: unit, edge, integration, e2e, security, performance,
accessibility (server + web, pytest); android-unit (Gradle, JaCoCo);
android-e2e (emulator); ios-logic (Swift in Docker); static-security
(Bandit, Semgrep, pip-audit, OSV for Gradle); mutation (mutmut, only with
MUTATION=1 or ONLY=mutation: it takes a while).

A category that cannot run here (no emulator, no Docker) is reported as
SKIPPED with the reason, never as passed. Results also go to
docs/testing/last-run.json for the report.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
PY = str(SERVER / ".venv/bin/python")
OUT = SERVER / "cache/qa"
LAST_RUN = ROOT / "docs/testing/last-run.json"

PYTEST_CATEGORIES = {
    "unit": ["tests/unit"],
    "edge": ["tests/edge"],
    "integration": ["tests/integration", "tests/test_api.py"],
    "e2e": ["tests/e2e"],
    "security": ["tests/security"],
    "performance": ["tests/perf"],
    "accessibility": ["tests/a11y"],
}
# pytest-xdist workers per category (timing-sensitive ones run alone).
WORKERS = {"unit": "4", "edge": "6", "integration": "8", "security": "6", "e2e": "4"}


def run(cmd, cwd, env=None, timeout=None, log_name=None):
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    log = OUT / f"{log_name or 'run'}.log"
    with open(log, "w") as fh:
        try:
            p = subprocess.run(cmd, cwd=cwd, env={**os.environ, **(env or {})}, stdout=fh,
                               stderr=subprocess.STDOUT, timeout=timeout)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            rc = 124
    return rc, time.time() - t0, log


def junit_counts(paths) -> dict:
    c = {"passed": 0, "failed": 0, "skipped": 0, "total": 0}
    for path in paths:
        if not Path(path).exists():
            continue
        root = ET.parse(path).getroot()
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        for s in suites:
            tests = int(s.get("tests", 0))
            fail = int(s.get("failures", 0)) + int(s.get("errors", 0))
            skip = int(s.get("skipped", 0))
            c["total"] += tests
            c["failed"] += fail
            c["skipped"] += skip
            c["passed"] += tests - fail - skip
    return c


def pytest_category(name: str) -> dict:
    xml = OUT / f"{name}.xml"
    xml.unlink(missing_ok=True)
    cmd = [PY, "-m", "pytest", *PYTEST_CATEGORIES[name], "-q", f"--junitxml={xml}",
           "--cov", "--cov-append", "--cov-report=", "-p", "no:cacheprovider"]
    if name in WORKERS:
        cmd += ["-n", WORKERS[name]]
    rc, secs, log = run(cmd, SERVER, log_name=name, timeout=3600)
    counts = junit_counts([xml])
    status = "PASS" if rc == 0 else ("FAIL" if counts["total"] else "ERROR")
    if rc == 5:  # no tests collected
        status = "EMPTY"
    return {**counts, "status": status, "seconds": round(secs, 1), "log": str(log.relative_to(ROOT))}


def android_unit() -> dict:
    if not (ROOT / "android/gradlew").exists():
        return {"status": "SKIPPED", "reason": "no gradle wrapper"}
    rc, secs, log = run(["./gradlew", "--no-daemon", "-q", "testDebugUnitTest", "createDebugUnitTestCoverageReport"],
                        ROOT / "android", log_name="android-unit", timeout=3600)
    counts = junit_counts(sorted((ROOT / "android/app/build/test-results/testDebugUnitTest").glob("*.xml")))
    cov = None
    report = ROOT / "android/app/build/reports/coverage/test/debug/report.xml"
    if report.exists():
        r = ET.parse(report).getroot()
        for ctr in r.findall("counter"):
            if ctr.get("type") == "BRANCH":
                m, c = int(ctr.get("missed")), int(ctr.get("covered"))
                cov = round(100 * c / (m + c), 1) if m + c else None
    return {**counts, "status": "PASS" if rc == 0 else "FAIL", "seconds": round(secs, 1),
            "branch_coverage": cov, "log": str(log.relative_to(ROOT))}


def android_e2e() -> dict:
    sdk = Path(os.environ.get("ANDROID_SDK_ROOT", Path.home() / "Android/Sdk"))
    if not (sdk / "emulator/emulator").exists() or not Path("/dev/kvm").exists():
        return {"status": "SKIPPED", "reason": "no Android emulator/KVM on this machine"}
    rc, secs, log = run(["./gradlew", "--no-daemon", "-q", "assembleDebug", "-Pe2eHooks=true"], ROOT / "android",
                        log_name="android-assemble", timeout=1800)
    if rc != 0:
        return {"status": "ERROR", "reason": "assembleDebug failed", "log": str(log.relative_to(ROOT))}
    rc, secs, log = run([PY, "e2e/e2e.py"], ROOT / "android", env={"CONTINUE": "1"},
                        log_name="android-e2e", timeout=3600)
    report = ROOT / "android/e2e/out/report.json"
    steps = json.loads(report.read_text()) if report.exists() else []
    if isinstance(steps, dict):
        steps = steps.get("results", [])
    passed = sum(1 for s in steps if s.get("ok"))
    failed = sum(1 for s in steps if not s.get("ok"))
    return {"passed": passed, "failed": failed, "skipped": 0, "total": passed + failed,
            "status": "PASS" if rc == 0 and failed == 0 else "FAIL", "seconds": round(secs, 1),
            "log": str(log.relative_to(ROOT))}


def ios_logic() -> dict:
    if not shutil.which("docker"):
        return {"status": "SKIPPED", "reason": "no Docker (needed for the Linux Swift toolchain)"}
    script = ROOT / "ios/Tools/linux-test.sh"
    xml = ROOT / "ios/Tools/LinuxTests/.build/xunit.xml"
    xml.unlink(missing_ok=True)
    rc, secs, log = run(["bash", str(script)], ROOT / "ios", log_name="ios-logic", timeout=3600)
    counts = junit_counts([xml])
    return {**counts, "status": "PASS" if rc == 0 else "FAIL", "seconds": round(secs, 1),
            "log": str(log.relative_to(ROOT))}


def static_security() -> dict:
    rc, secs, log = run([PY, str(ROOT / "tools/security_scan.py")], ROOT, log_name="static-security",
                        timeout=3600)
    summary = OUT / "security-summary.json"
    data = json.loads(summary.read_text()) if summary.exists() else {}
    return {"status": "PASS" if rc == 0 else "FAIL", "seconds": round(secs, 1), **data,
            "log": str(log.relative_to(ROOT))}


def mutation() -> dict:
    rc, secs, log = run([PY, str(ROOT / "tools/mutation.py")], ROOT, log_name="mutation", timeout=4 * 3600)
    summary = OUT / "mutation-summary.json"
    data = json.loads(summary.read_text()) if summary.exists() else {}
    return {"status": "PASS" if rc == 0 else "FAIL", "seconds": round(secs, 1), **data,
            "log": str(log.relative_to(ROOT))}


def coverage_report() -> float | None:
    subprocess.run([PY, "-m", "coverage", "combine"], cwd=SERVER, capture_output=True)
    p = subprocess.run([PY, "-m", "coverage", "json", "-o", str(OUT / "coverage.json"), "-q"],
                       cwd=SERVER, capture_output=True)
    subprocess.run([PY, "-m", "coverage", "html", "-q"], cwd=SERVER, capture_output=True)
    if p.returncode != 0 or not (OUT / "coverage.json").exists():
        return None
    totals = json.loads((OUT / "coverage.json").read_text())["totals"]
    return round(totals["percent_covered"], 1)


def main() -> int:
    only = {x for x in os.environ.get("ONLY", "").split(",") if x}
    skip = {x for x in os.environ.get("SKIP", "").split(",") if x}
    order = [*PYTEST_CATEGORIES, "android-unit", "android-e2e", "ios-logic", "static-security", "mutation"]
    want = [c for c in order if (not only or c in only) and c not in skip]
    if "mutation" in want and not (only or os.environ.get("MUTATION") == "1"):
        want.remove("mutation")

    OUT.mkdir(parents=True, exist_ok=True)
    subprocess.run([PY, "-m", "coverage", "erase"], cwd=SERVER, capture_output=True)
    results = {}
    for cat in want:
        print(f"==> {cat} …", flush=True)
        if cat in PYTEST_CATEGORIES:
            results[cat] = pytest_category(cat)
        else:
            results[cat] = {"android-unit": android_unit, "android-e2e": android_e2e, "ios-logic": ios_logic,
                            "static-security": static_security, "mutation": mutation}[cat]()
        r = results[cat]
        print(f"    {r['status']}" + (f"  {r.get('passed', 0)} passed, {r.get('failed', 0)} failed"
                                        if "total" in r else "") + (f"  ({r.get('reason')})" if r.get("reason") else ""),
              flush=True)

    cov = coverage_report() if any(c in PYTEST_CATEGORIES for c in want) else None
    subprocess.run([PY, str(ROOT / "tools/traceability.py")], cwd=ROOT, capture_output=True)

    print("\n" + "=" * 78)
    print(f"{'Category':<17}{'Status':<9}{'Passed':>8}{'Failed':>8}{'Skipped':>9}{'Time':>9}  Notes")
    print("-" * 78)
    for cat, r in results.items():
        note = r.get("reason") or ""
        if cat == "android-unit" and r.get("branch_coverage") is not None:
            note = f"JaCoCo branch {r['branch_coverage']}%"
        if cat == "static-security":
            note = r.get("note", "")
        if cat == "mutation" and r.get("score") is not None:
            note = f"mutation score {r['score']}%"
        print(f"{cat:<17}{r['status']:<9}{r.get('passed', ''):>8}{r.get('failed', ''):>8}"
              f"{r.get('skipped', ''):>9}{str(r.get('seconds', '')) + 's':>9}  {note}")
    print("-" * 78)
    if cov is not None:
        print(f"Python coverage (branch-aware, all categories): {cov}%  -> server/cache/coverage-html/index.html")
    bad = [c for c, r in results.items() if r["status"] in ("FAIL", "ERROR")]
    print("RESULT:", "ALL GREEN" if not bad else "FAILED: " + ", ".join(bad))
    print("=" * 78)
    LAST_RUN.write_text(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M:%S"), "python_coverage": cov,
                                    "results": results}, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
