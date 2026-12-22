#!/usr/bin/env python3
"""Static security checks for the whole repo.

  * Bandit    - Python SAST over server/ (tests and venvs excluded)
  * Semgrep   - rule packs for Python/Flask, JavaScript, Kotlin, Swift, secrets
  * pip-audit - known vulnerabilities in server/requirements*.txt
  * OSV       - known vulnerabilities in the Android app's resolved Gradle
                dependencies (queried from api.osv.dev)

A finding fails the run unless it is listed, with a reason, in
tools/security_baseline.json. Raw tool output lands in server/cache/qa/.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / "server/.venv/bin"
OUT = ROOT / "server/cache/qa"
BASELINE = json.loads((ROOT / "tools/security_baseline.json").read_text())
EXCLUDE_DIRS = ["server/.venv", "server/lib", "server/lib64", "server/bin", "server/include",
                "server/cache", "server/mutants", "android/app/build", "android/.gradle", "ios/Tools/LinuxTests/.build",
                "server/tests", "node_modules"]


def source_line(path: str, line: int) -> str:
    """The flagged line's own text, whitespace-normalised: a key that
    survives edits elsewhere in the file (line numbers do not)."""
    try:
        text = (ROOT / path).read_text(errors="replace").splitlines()[line - 1]
    except (OSError, IndexError):
        return f"line {line}"
    return " ".join(text.split())[:100]


def accepted(tool: str, key: str) -> str | None:
    for entry in BASELINE.get(tool, []):
        if entry["key"] == key:
            return entry["reason"]
    return None


# REQ-SEC-005: Python SAST; any finding not triaged in the baseline fails the run.
def bandit() -> list[dict]:
    out = OUT / "bandit.json"
    subprocess.run([str(VENV / "bandit"), "-r", "server", "-f", "json", "-o", str(out), "-q",
                    "-x", ",".join(EXCLUDE_DIRS)], cwd=ROOT)
    data = json.loads(out.read_text())
    findings = []
    for r in data.get("results", []):
        if r["issue_severity"] not in ("HIGH", "MEDIUM"):
            continue
        key = f"{r['test_id']}:{r['filename']}:{source_line(r['filename'], r['line_number'])}"
        findings.append({"tool": "bandit", "key": key, "severity": r["issue_severity"],
                         "where": f"{r['filename']}:{r['line_number']}", "what": r["issue_text"]})
    return findings


# REQ-SEC-005: Semgrep packs for every language in the repo, secrets included.
def semgrep() -> list[dict]:
    out = OUT / "semgrep.json"
    cmd = [str(VENV / "semgrep"), "scan", "--metrics=off", "--quiet", "--json", "-o", str(out),
           "--config", "p/python", "--config", "p/flask", "--config", "p/javascript",
           "--config", "p/kotlin", "--config", "p/swift", "--config", "p/secrets"]
    for d in EXCLUDE_DIRS:
        cmd += ["--exclude", d]
    cmd += ["--exclude", "*.apk", "--exclude", "android/e2e/out"]
    subprocess.run(cmd, cwd=ROOT)
    data = json.loads(out.read_text())
    findings = []
    for r in data.get("results", []):
        sev = r["extra"].get("severity", "INFO")
        if sev not in ("ERROR", "WARNING"):
            continue
        key = f"{r['check_id'].split('.')[-1]}:{r['path']}:{source_line(r['path'], r['start']['line'])}"
        findings.append({"tool": "semgrep", "key": key, "severity": sev,
                         "where": f"{r['path']}:{r['start']['line']}", "what": r["extra"]["message"][:200]})
    return findings


# REQ-SEC-004: known vulnerabilities in the server's pinned Python packages.
def pip_audit() -> list[dict]:
    findings = []
    for req in ("server/requirements.txt", "server/requirements-ml.txt"):
        out = OUT / f"pip-audit-{Path(req).stem}.json"
        subprocess.run([str(VENV / "pip-audit"), "-r", req, "-f", "json", "-o", str(out), "--progress-spinner", "off"],
                       cwd=ROOT, capture_output=True)
        if not out.exists():
            findings.append({"tool": "pip-audit", "key": f"error:{req}", "severity": "ERROR",
                             "where": req, "what": "pip-audit could not resolve the requirements"})
            continue
        data = json.loads(out.read_text())
        for dep in data.get("dependencies", []):
            for v in dep.get("vulns", []):
                key = f"{dep['name']}=={dep['version']}:{v['id']}"
                findings.append({"tool": "pip-audit", "key": key, "severity": "HIGH",
                                 "where": req, "what": f"{dep['name']} {dep['version']}: {v['id']} "
                                                       f"(fixed in {', '.join(v.get('fix_versions') or ['?'])})"})
    return findings


def gradle_deps() -> list[tuple[str, str, str]]:
    p = subprocess.run(["./gradlew", "--no-daemon", "-q", ":app:dependencies",
                        "--configuration", "releaseRuntimeClasspath"],
                       cwd=ROOT / "android", capture_output=True, text=True, timeout=1800)
    deps = set()
    for line in p.stdout.splitlines():
        m = re.search(r"[+\\]--- ([\w.\-]+):([\w.\-]+):([\w.\-]+)(?: -> ([\w.\-]+))?", line)
        if m:
            deps.add((m.group(1), m.group(2), m.group(4) or m.group(3)))
    return sorted(deps)


# REQ-SEC-004: known vulnerabilities in the Android app's resolved dependencies.
def osv_gradle() -> list[dict]:
    deps = gradle_deps()
    (OUT / "gradle-deps.txt").write_text("\n".join(":".join(d) for d in deps))
    if not deps:
        return [{"tool": "osv", "key": "error:no-deps", "severity": "ERROR", "where": "android",
                 "what": "could not list Gradle dependencies"}]
    findings = []
    for i in range(0, len(deps), 500):
        chunk = deps[i:i + 500]
        body = json.dumps({"queries": [{"package": {"ecosystem": "Maven", "name": f"{g}:{a}"}, "version": v}
                                       for g, a, v in chunk]}).encode()
        req = urllib.request.Request("https://api.osv.dev/v1/querybatch", data=body,
                                     headers={"Content-Type": "application/json"})
        res = json.loads(urllib.request.urlopen(req, timeout=60).read())
        for (g, a, v), r in zip(chunk, res.get("results", [])):
            for vuln in r.get("vulns", []) or []:
                key = f"{g}:{a}:{v}:{vuln['id']}"
                findings.append({"tool": "osv", "key": key, "severity": "HIGH",
                                 "where": "android/app (releaseRuntimeClasspath)", "what": f"{g}:{a} {v}: {vuln['id']}"})
    (OUT / "osv.json").write_text(json.dumps(findings, indent=1))
    return findings


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    all_findings = []
    for name, fn in (("bandit", bandit), ("semgrep", semgrep), ("pip-audit", pip_audit), ("osv", osv_gradle)):
        try:
            fs = fn()
        except Exception as e:  # a tool that cannot run is a failure, not a pass
            fs = [{"tool": name, "key": f"error:{type(e).__name__}", "severity": "ERROR",
                   "where": "-", "what": str(e)[:300]}]
        print(f"[{name}] {len(fs)} finding(s)")
        all_findings += fs
    # pip-audit lists a vulnerability once per alias; keep one per key.
    unique = {}
    for f in all_findings:
        unique.setdefault((f["tool"], f["key"]), f)
    all_findings = list(unique.values())
    open_, triaged = [], []
    for f in all_findings:
        reason = accepted(f["tool"], f["key"])
        (triaged if reason else open_).append({**f, "reason": reason} if reason else f)
    for f in open_:
        print(f"  OPEN  {f['tool']:<9} {f['severity']:<7} {f['where']}  {f['what']}\n        key: {f['key']}")
    for f in triaged:
        print(f"  ok    {f['tool']:<9} {f['where']}  (triaged: {f['reason']})")
    summary = {"open": len(open_), "triaged": len(triaged),
               "by_tool": {t: sum(1 for f in all_findings if f["tool"] == t) for t in ("bandit", "semgrep", "pip-audit", "osv")},
               "note": f"{len(open_)} open, {len(triaged)} triaged findings",
               "open_findings": open_}
    (OUT / "security-summary.json").write_text(json.dumps(summary, indent=1))
    return 1 if open_ else 0


if __name__ == "__main__":
    sys.exit(main())
