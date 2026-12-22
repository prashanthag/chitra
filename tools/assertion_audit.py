#!/usr/bin/env python3
"""Look for tests that can never fail.

Flags, for the Python tests (AST) and the Kotlin/Swift tests (text):
  * a test with no assertion at all (no assert, pytest.raises, assert*/XCTAssert*/
    verify call, and no call to a helper whose name says it checks something)
  * an assertion that is always true: `assert x == x`, `assert True`,
    `assert (a, b)` (a non-empty tuple), `assert "text"`, `assertTrue(true)`
  * a `try` in a test whose handler swallows every exception (`except:` or
    `except Exception/BaseException:` without re-raising)
  * `pytest.raises(Exception)`, which passes on any error at all

Prints each finding with its place; exit 1 if there is any. Findings that
are reviewed and fine go in ALLOWED with the reason.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY_TESTS = ROOT / "server/tests"
KT_TESTS = ROOT / "android/app/src/test"
SWIFT_TESTS = ROOT / "ios/ChitraTests"

# Helper names that check something: a call to one counts as an assertion.
CHECKING_HELPER = re.compile(r"^(assert|expect|check|verify|must|ensure|wait_for|require)", re.I)

# "path::test" -> reason, for findings reviewed and accepted.
ALLOWED: dict[str, str] = {}


def _is_assert_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
    if CHECKING_HELPER.match(name) or name in ("fail", "raises", "warns", "approx"):
        return True
    return False


def _always_true(test: ast.AST) -> str | None:
    if isinstance(test, ast.Constant) and test.value:
        return "asserts a truthy constant"
    if isinstance(test, (ast.Tuple, ast.List, ast.Set)) and test.elts:
        return "asserts a non-empty tuple/list (always true)"
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        left, right = ast.dump(test.left), ast.dump(test.comparators[0])
        if left == right and isinstance(test.ops[0], (ast.Eq, ast.Is, ast.GtE, ast.LtE, ast.In)):
            return "compares a value with itself"
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        for v in test.values:
            if isinstance(v, ast.Constant) and v.value:
                return "`or <truthy constant>` makes it always true"
    return None


def _swallows_everything(handler: ast.ExceptHandler) -> bool:
    t = handler.type
    broad = t is None or (isinstance(t, ast.Name) and t.id in ("Exception", "BaseException"))
    if not broad:
        return False
    return not any(isinstance(n, ast.Raise) for n in ast.walk(handler))


def audit_python() -> list[str]:
    out = []
    for path in sorted(PY_TESTS.rglob("*.py")):
        rel = path.relative_to(ROOT)
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.name.startswith("test"):
                continue
            where = f"{rel}::{node.name}"
            has_check = False
            for n in ast.walk(node):
                if isinstance(n, ast.Assert):
                    has_check = True
                    why = _always_true(n.test)
                    if why:
                        out.append(f"{where} (line {n.lineno}): {why}")
                elif _is_assert_call(n):
                    has_check = True
                    call = n
                    f = call.func
                    if (isinstance(f, ast.Attribute) and f.attr == "raises" and call.args
                            and isinstance(call.args[0], ast.Name) and call.args[0].id in ("Exception", "BaseException")):
                        out.append(f"{where} (line {call.lineno}): pytest.raises({call.args[0].id}) passes on any error")
                elif isinstance(n, ast.Try):
                    for h in n.handlers:
                        if _swallows_everything(h):
                            out.append(f"{where} (line {h.lineno}): except-all handler swallows failures")
            if not has_check:
                out.append(f"{where} (line {node.lineno}): no assertion")
    return out


KT_TEST = re.compile(r"@Test[^\n]*\n(?:\s*@[^\n]*\n)*\s*fun\s+`?([^`(\s]+)`?\s*\(")
KT_CHECK = re.compile(r"\b(assert\w*|expect\w*|verify\w*|fail)\s*[({]|shouldBe|isEqualTo|assertThat|check\w*\(")
SW_TEST = re.compile(r"func\s+(test\w+)\s*\(")
SW_CHECK = re.compile(r"\bXCT(Assert\w*|Fail|Unwrap)\b|\bexpect\w*\(|\bcheck\w*\(")
ALWAYS_TRUE_TEXT = [
    (re.compile(r"assertTrue\(\s*true\s*\)|XCTAssertTrue\(\s*true\s*\)|XCTAssert\(\s*true\s*\)"), "asserts true"),
    (re.compile(r"assertEquals\(\s*(\w+)\s*,\s*\1\s*\)|XCTAssertEqual\(\s*(\w+)\s*,\s*\2\s*\)"), "compares a value with itself"),
    (re.compile(r"catch\s*\(\s*\w+\s*:\s*(Exception|Throwable)\s*\)\s*\{\s*\}"), "empty catch-all"),
    (re.compile(r"catch\s*\{\s*\}"), "empty catch-all"),
]


def _bodies(text: str, starts: list[tuple[str, int]]):
    """Split a file into (test name, body text) by consecutive test starts."""
    for k, (name, pos) in enumerate(starts):
        end = starts[k + 1][1] if k + 1 < len(starts) else len(text)
        yield name, pos, text[pos:end]


def audit_text(root: Path, glob: str, test_re: re.Pattern, check_re: re.Pattern) -> list[str]:
    out = []
    for path in sorted(root.rglob(glob)):
        text = path.read_text()
        rel = path.relative_to(ROOT)
        starts = [(m.group(1), m.start()) for m in test_re.finditer(text)]
        for name, pos, body in _bodies(text, starts):
            line = text.count("\n", 0, pos) + 1
            if not check_re.search(body):
                out.append(f"{rel}::{name} (line {line}): no assertion")
            for rx, why in ALWAYS_TRUE_TEXT:
                for m in rx.finditer(body):
                    out.append(f"{rel}::{name} (line {line + body.count(chr(10), 0, m.start())}): {why}")
    return out


def main() -> int:
    findings = audit_python()
    findings += audit_text(KT_TESTS, "*.kt", KT_TEST, KT_CHECK)
    findings += audit_text(SWIFT_TESTS, "*.swift", SW_TEST, SW_CHECK)
    open_ = [f for f in findings if f.split(" (line")[0] not in ALLOWED]
    for f in open_:
        print(f)
    for key, why in ALLOWED.items():
        print(f"accepted  {key}: {why}")
    print(f"{len(open_)} finding(s)")
    return 1 if open_ else 0


if __name__ == "__main__":
    sys.exit(main())
