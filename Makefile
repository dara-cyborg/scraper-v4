.PHONY: setup check run e2e
ifeq ($(OS),Windows_NT)
PYTHON ?= $(or $(firstword $(wildcard .tools/python/cpython-3.12.*/python.exe)),py -3.12)
VENV = .venv/Scripts/python.exe
else
PYTHON ?= python3.12
VENV = .venv/bin/python
endif

setup:
	$(PYTHON) -m venv .venv
	$(VENV) -m pip install -r backend/requirements.txt -r backend/requirements-dev.txt
	$(VENV) scripts/setup_fribidi.py
	npm ci

check:
	$(VENV) -m ruff check backend tests
	$(VENV) -m ruff format --check backend tests
	$(VENV) -m mypy --strict backend/app/core
	$(VENV) -m pytest -q
	npm test

run:
	$(VENV) -m backend.app.main

e2e:
	npm run e2e
