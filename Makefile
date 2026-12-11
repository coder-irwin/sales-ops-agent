PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin

.PHONY: install run demo test eval clean

install:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q -r requirements.txt

run:            ## uses LLM_PROVIDER from .env (falls back to demo without a key)
	$(BIN)/uvicorn app.main:app --reload --port 8000

demo:
	LLM_PROVIDER=demo $(BIN)/uvicorn app.main:app --port 8000

test:
	$(BIN)/python -m pytest -q

eval:
	$(BIN)/python scripts/eval.py

clean:
	rm -rf $(VENV) .pytest_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
