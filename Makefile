# One command for the whole test suite (see docs/testing/overview.md).
#
#   make test-all                  every category this machine can run, one summary
#   make test-all ONLY=unit,edge   a subset (unit edge integration e2e security
#                                  performance accessibility android-unit android-e2e
#                                  ios-logic static-security mutation)
#   make test-all MUTATION=1       also run mutation testing (slow)
#   make repeat-runs               every suite 5 times in random order; reports flaky tests
#   make test-setup                install the Python test tooling and the browser

PY := server/.venv/bin/python

.PHONY: test-all test-setup test-server mutation traceability security repeat-runs

test-all:
	@ONLY="$(ONLY)" SKIP="$(SKIP)" MUTATION="$(MUTATION)" $(PY) tools/test_all.py

test-setup:
	server/.venv/bin/pip install -r server/requirements.txt -r server/requirements-dev.txt
	$(PY) -m playwright install chromium

test-server:
	cd server && .venv/bin/python -m pytest

mutation:
	@ONLY=mutation $(PY) tools/test_all.py

security:
	@ONLY=security,static-security $(PY) tools/test_all.py

traceability:
	$(PY) tools/traceability.py

repeat-runs:
	@RUNS="$(RUNS)" SKIP="$(SKIP)" $(PY) tools/repeat_runs.py
