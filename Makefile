# Developer shortcuts. Run them inside an activated virtual environment (CONTRIBUTING.md).
PYTHON ?= python3

.PHONY: install fmt lint type test cov build wheel-check bpf clean

install:
	$(PYTHON) -m pip install -e '.[dev]'

fmt:
	$(PYTHON) -m ruff check --select I --fix .
	$(PYTHON) -m ruff format .

lint:
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m ruff check .
	@if grep -rnE 'shell[[:space:]]*=[[:space:]]*True|os\.system\(' src; then \
		echo "error: shell=True or os.system in src/ (CONTRIBUTING.md)" >&2; exit 1; fi

type:
	$(PYTHON) -m mypy src

test:
	$(PYTHON) -m pytest

cov:
	$(PYTHON) -m pytest --cov=netbench_ci --cov-branch --cov-report=term-missing

# The wheel needs the BPF objects (hatch_build.py, ADR-0009), so they are built first.
build: bpf
	rm -rf dist
	$(PYTHON) -m build
	$(PYTHON) -m twine check dist/*

# The T4.7 acceptance: only the wheel, in a fresh venv, far from this checkout.
wheel-check: build
	rm -rf build/wheel-check
	$(PYTHON) -m venv build/wheel-check
	build/wheel-check/bin/python -m pip install -q dist/*.whl
	build/wheel-check/bin/python -I scripts/check_wheel.py

bpf:
	@test -f bpf/Makefile || { echo "bpf/ does not exist yet (task T2.1)" >&2; exit 1; }
	$(MAKE) -C bpf

# Removes build output and tool caches only. Never touches .netbench/ (results and baselines).
clean:
	rm -rf build dist .pytest_cache .mypy_cache .ruff_cache .coverage coverage.xml htmlcov
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
	@if test -f bpf/Makefile; then $(MAKE) -C bpf clean; fi
