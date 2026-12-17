VENV := .venv
PY := $(VENV)/bin/python
SKYDIVE := $(VENV)/bin/skydive

.PHONY: setup setup-qt5 gui demo doctor test lint clean install-desktop

setup:
	uv venv --python 3.12 $(VENV)
	uv pip install --python $(PY) -e ".[gui,dev]"

setup-qt5:
	uv venv --python 3.12 --system-site-packages $(VENV)
	uv pip install --python $(PY) -e ".[dev]"

gui:
	$(SKYDIVE) gui

demo:
	$(SKYDIVE) demo

doctor:
	$(SKYDIVE) doctor

test:
	$(VENV)/bin/pytest

lint:
	$(VENV)/bin/ruff check src tests

install-desktop:
	$(SKYDIVE) install-desktop

clean:
	rm -rf .pytest_cache .ruff_cache build dist src/*.egg-info
