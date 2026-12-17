# Start and stop the local app. The first `make up` creates .venv and installs everything.

PYTHON ?= python3
HOST ?= 127.0.0.1
PORT ?= 8000
VENV := .venv
BIN := $(VENV)/bin
RUNTIME := .runtime
PID := $(RUNTIME)/app.pid
LOG := $(RUNTIME)/app.log

.PHONY: up down restart status logs test setup

up: $(BIN)/uvicorn
	@mkdir -p $(RUNTIME)
	@if [ -f $(PID) ] && kill -0 $$(cat $(PID)) 2>/dev/null; then \
		echo "Already running at http://$(HOST):$(PORT) (PID $$(cat $(PID)))"; \
	else \
		nohup $(BIN)/python -m uvicorn app.main:app --host $(HOST) --port $(PORT) > $(LOG) 2>&1 & echo $$! > $(PID); \
		for i in 1 2 3 4 5 6 7 8 9 10; do \
			if curl -fs -o /dev/null http://$(HOST):$(PORT)/; then break; fi; \
			if ! kill -0 $$(cat $(PID)) 2>/dev/null; then echo "The app did not start. See $(LOG)"; rm -f $(PID); exit 1; fi; \
			sleep 1; \
		done; \
		echo "Running at http://$(HOST):$(PORT) (PID $$(cat $(PID))). Logs: make logs"; \
	fi

down:
	@if [ -f $(PID) ] && kill -0 $$(cat $(PID)) 2>/dev/null; then \
		kill $$(cat $(PID)) && echo "Stopped (PID $$(cat $(PID)))"; \
	else \
		echo "Not running"; \
	fi
	@rm -f $(PID)

restart: down up

status:
	@if [ -f $(PID) ] && kill -0 $$(cat $(PID)) 2>/dev/null; then \
		echo "Running at http://$(HOST):$(PORT) (PID $$(cat $(PID)))"; \
	else \
		echo "Not running"; \
	fi

logs:
	@tail -f $(LOG)

test: $(BIN)/uvicorn
	$(BIN)/python -m unittest discover -s tests

setup: $(BIN)/uvicorn

# Recreated only when requirements.txt changes or the environment is missing.
$(BIN)/uvicorn: requirements.txt
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install -r requirements.txt
	$(BIN)/python -m playwright install chromium
	@touch $@
