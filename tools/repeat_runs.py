#!/usr/bin/env python3
"""Run the suites several times, each in a new random order, and report
every test whose result is not the same in all runs (the flaky-test check).

    make repeat-runs                   # 5 runs
    RUNS=3 make repeat-runs
    SKIP=android-e2e make repeat-runs  # leave out the ~4 min emulator journey

One run is:
  * server   the whole server + web pytest suite in one xdist pool, in a new
             pytest-randomly order (the seed is printed and saved), perf aside
  * perf     the latency budgets on their own, also in random order: they
             measure wall-clock time, so they never share the CPU
  * android-unit  the JVM tests again (Gradle --rerun; JUnit's order is fixed)
  * ios-logic     the XCTest suite (swift test --parallel: order varies)
  * android-e2e   the emulator journey (its steps are a fixed story by design)

Results: server/cache/qa/repeat-runs.json. Exit 1 if any test is flaky or
any run failed.
"""
from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
PY = str(SERVER / ".venv/bin/python")
OUT = SERVER / "cache/qa/repeat"


def run(cmd, cwd, log, env=None, timeout=3600) -> int:
    with open(log, "w") as fh:
        try:
            return subprocess.run(cmd, cwd=cwd, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout,
                                  env={**os.environ, **(env or {})}).returncode
        except subprocess.TimeoutExpired:
            return 124


def junit_outcomes(paths) -> dict[str, str]:
    """test id -> passed | failed | skipped, from JUnit/xUnit XML files."""
    out = {}
    for path in paths:
        if not Path(path).exists():
            continue
        for case in ET.parse(path).getroot().iter("testcase"):
            tid = f"{case.get('classname')}::{case.get('name')}"
            if case.find("failure") is not None or case.find("error") is not None:
                out[tid] = "failed"
            elif case.find("skipped") is not None:
                out[tid] = "skipped"
            else:
                out[tid] = "passed"
    return out


def server(i: int, seed: int) -> dict[str, str]:
    xml = OUT / f"server-{i}.xml"
    run([PY, "-m", "pytest", "tests", "-q", "-n", "8", "-m", "not perf", f"--randomly-seed={seed}",
         f"--junitxml={xml}", "-p", "no:cacheprovider"], SERVER, OUT / f"server-{i}.log")
    return junit_outcomes([xml])


def perf(i: int, seed: int) -> dict[str, str]:
    xml = OUT / f"perf-{i}.xml"
    run([PY, "-m", "pytest", "tests/perf", "-q", f"--randomly-seed={seed}", f"--junitxml={xml}",
         "-p", "no:cacheprovider"], SERVER, OUT / f"perf-{i}.log")
    return junit_outcomes([xml])


def android_unit(i: int, seed: int) -> dict[str, str]:
    results = ROOT / "android/app/build/test-results/testDebugUnitTest"
    shutil.rmtree(results, ignore_errors=True)
    run(["./gradlew", "--no-daemon", "-q", "testDebugUnitTest", "--rerun"], ROOT / "android",
        OUT / f"android-unit-{i}.log")
    return {f"android:{k}": v for k, v in junit_outcomes(sorted(results.glob("*.xml"))).items()}


def ios_logic(i: int, seed: int) -> dict[str, str]:
    xml = ROOT / "ios/Tools/LinuxTests/.build/xunit.xml"
    xml.unlink(missing_ok=True)
    run(["bash", str(ROOT / "ios/Tools/linux-test.sh")], ROOT / "ios", OUT / f"ios-logic-{i}.log")
    return {f"ios:{k}": v for k, v in junit_outcomes([xml]).items()}


def android_e2e(i: int, seed: int) -> dict[str, str]:
    report = ROOT / "android/e2e/out/report.json"
    report.unlink(missing_ok=True)
    run([PY, "e2e/e2e.py"], ROOT / "android", OUT / f"android-e2e-{i}.log", env={"CONTINUE": "1"})
    steps = json.loads(report.read_text()) if report.exists() else []
    if isinstance(steps, dict):
        steps = steps.get("results", [])
    return {f"android-e2e::{s.get('step')}": "passed" if s.get("ok") else "failed" for s in steps}


def available() -> dict:
    sdk = Path(os.environ.get("ANDROID_SDK_ROOT", Path.home() / "Android/Sdk"))
    return {
        "server": True,
        "perf": True,
        "android-unit": (ROOT / "android/gradlew").exists(),
        "ios-logic": bool(shutil.which("docker")),
        "android-e2e": (sdk / "emulator/emulator").exists() and Path("/dev/kvm").exists(),
    }


def main() -> int:
    runs = int(os.environ.get("RUNS") or 5)
    skip = {x for x in os.environ.get("SKIP", "").split(",") if x}
    suites = {"server": server, "perf": perf, "android-unit": android_unit,
              "ios-logic": ios_logic, "android-e2e": android_e2e}
    can = available()
    want = [s for s in suites if s not in skip and can[s]]
    not_run = sorted(s for s in suites if s not in want)
    OUT.mkdir(parents=True, exist_ok=True)
    if "android-e2e" in want:
        rc = run(["./gradlew", "--no-daemon", "-q", "assembleDebug", "-Pe2eHooks=true"], ROOT / "android",
                 OUT / "android-assemble.log", timeout=1800)
        if rc != 0:
            print("assembleDebug failed; leaving out android-e2e")
            want.remove("android-e2e")
            not_run.append("android-e2e")

    history: dict[str, list[str]] = {}
    seeds = []
    for i in range(1, runs + 1):
        seed = random.randrange(1, 2**31)
        seeds.append(seed)
        print(f"==> run {i}/{runs}  (pytest-randomly seed {seed})", flush=True)
        for s in want:
            t0 = time.time()
            got = suites[s](i, seed)
            for tid, outcome in got.items():
                history.setdefault(tid, ["absent"] * (i - 1)).append(outcome)
            failed = sorted(t for t, o in got.items() if o == "failed")
            print(f"    {s:<13} {sum(o == 'passed' for o in got.values()):>5} passed  {len(failed):>3} failed"
                  f"  {time.time() - t0:6.1f}s" + (f"  {failed[:3]}" if failed else ""), flush=True)
        for tid, seen in history.items():          # tests missing from this run
            if len(seen) < i:
                seen.append("absent")

    flaky = {t: seen for t, seen in history.items() if len(set(seen)) > 1}
    failing = {t: seen for t, seen in history.items() if set(seen) == {"failed"}}
    summary = {"runs": runs, "seeds": seeds, "suites": want, "not_run": not_run, "tests": len(history),
               "flaky": flaky, "always_failing": sorted(failing)}
    (OUT.parent / "repeat-runs.json").write_text(json.dumps(summary, indent=1))
    print(f"\n{len(history)} tests, {runs} runs, seeds {seeds}")
    if not_run:
        print(f"not run here: {', '.join(not_run)}")
    for t, seen in flaky.items():
        print(f"  FLAKY  {t}: {seen}")
    for t in failing:
        print(f"  FAILS EVERY RUN  {t}")
    print("RESULT: " + ("STABLE, ALL GREEN" if not flaky and not failing else "NOT STABLE"))
    return 1 if flaky or failing else 0


if __name__ == "__main__":
    sys.exit(main())
