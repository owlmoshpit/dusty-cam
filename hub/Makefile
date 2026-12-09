.PHONY: venv test smoke run clean

VENV ?= .venv
PY   := $(VENV)/bin/python
DATA ?= ./data

venv:             ## create the project venv from pyproject.toml + uv.lock
	uv sync --extra dev

test:             ## unit + protocol tests
	$(PY) -m pytest

smoke:            ## start a real uvicorn and drive it with the raw camera client
	$(PY) tests/smoke.py

run:              ## serve locally on 127.0.0.1:8200
	HUB_DATA=$(DATA) $(PY) -m uvicorn hub.main:app --host 127.0.0.1 --port 8200

clean:
	rm -rf $(DATA) .pytest_cache **/__pycache__
