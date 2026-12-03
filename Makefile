ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
RUN := $(ROOT)/.run
LOG := $(ROOT)/.run/logs
VENV := $(ROOT)/.venv
PY := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
UVICORN := $(VENV)/bin/uvicorn

.PHONY: help venv deps mongo mongo-stop agent bank telephony frontend frontend-deps \
	dev stop status health

help:
	@echo "Targets: make deps | make dev | make stop | make stop-all | make status | make health"

$(VENV)/bin/python:
	python3 -m venv $(VENV)
	$(PIP) install --upgrade pip wheel

venv: $(VENV)/bin/python

deps: venv frontend-deps
	@echo "Installing CPU torch (if needed)…"
	@$(PY) -c "import torch" 2>/dev/null || $(PIP) install torch --index-url https://download.pytorch.org/whl/cpu
	$(PIP) install -r $(ROOT)/framewise-agent/requirements.txt
	$(PIP) install -r $(ROOT)/bank-server/requirements.txt
	$(PIP) install -r $(ROOT)/telephony-server/requirements.txt

frontend-deps:
	cd $(ROOT)/frontend && npm install

mongo:
	mkdir -p $(RUN) $(LOG)
	docker compose -f $(ROOT)/docker-compose.yml up -d mongo
	@echo "Waiting for MongoDB…"
	@for i in 1 2 3 4 5 6 7 8 9 10; do \
		docker compose -f $(ROOT)/docker-compose.yml exec -T mongo mongosh --quiet --eval 'db.runCommand({ ping: 1 })' >/dev/null 2>&1 && exit 0; \
		sleep 1; \
	done; \
	echo "MongoDB did not become ready"; exit 1

mongo-stop:
	docker compose -f $(ROOT)/docker-compose.yml stop mongo || true

agent:
	mkdir -p $(RUN) $(LOG)
	cd $(ROOT)/framewise-agent && \
	  PYTHONPATH=$(ROOT)/framewise-agent \
	  NLTK_DATA=$(ROOT)/framewise-agent/nltk_data \
	  $(UVICORN) app:app --host 0.0.0.0 --port $${AGENT_PORT:-8780} \
	  >$(LOG)/agent.log 2>&1 & echo $$! > $(RUN)/agent.pid
	@echo "agent pid=$$(cat $(RUN)/agent.pid)"

bank:
	mkdir -p $(RUN) $(LOG)
	cd $(ROOT)/bank-server && \
	  PYTHONPATH=$(ROOT)/bank-server \
	  $(UVICORN) app:app --host 0.0.0.0 --port $${BANK_PORT:-8781} \
	  >$(LOG)/bank.log 2>&1 & echo $$! > $(RUN)/bank.pid
	@echo "bank pid=$$(cat $(RUN)/bank.pid)"

telephony:
	mkdir -p $(RUN) $(LOG)
	cd $(ROOT)/telephony-server && \
	  PYTHONPATH=$(ROOT)/telephony-server \
	  $(UVICORN) app:app --host 0.0.0.0 --port $${TELEPHONY_PORT:-8782} \
	  >$(LOG)/telephony.log 2>&1 & echo $$! > $(RUN)/telephony.pid
	@echo "telephony pid=$$(cat $(RUN)/telephony.pid)"

frontend:
	mkdir -p $(RUN) $(LOG)
	cd $(ROOT)/frontend && \
	  npm run dev >$(LOG)/frontend.log 2>&1 & echo $$! > $(RUN)/frontend.pid
	@echo "frontend pid=$$(cat $(RUN)/frontend.pid)"

dev: deps mongo
	$(MAKE) bank
	@sleep 1
	$(MAKE) telephony
	@sleep 1
	$(MAKE) agent
	$(MAKE) frontend
	@echo ""
	@echo "Kavach POC up:"
	@echo "  frontend   http://127.0.0.1:3000"
	@echo "  agent      http://127.0.0.1:8780/health"
	@echo "  bank       http://127.0.0.1:8781/health"
	@echo "  telephony  http://127.0.0.1:8782/health"
	@echo "Logs: $(LOG)"

stop:
	@for name in frontend agent bank telephony; do \
	  if [ -f $(RUN)/$$name.pid ]; then \
	    pid=$$(cat $(RUN)/$$name.pid); \
	    kill $$pid 2>/dev/null || true; \
	    pkill -P $$pid 2>/dev/null || true; \
	    rm -f $(RUN)/$$name.pid; \
	    echo "stopped $$name"; \
	  fi; \
	done
	@echo "Mongo left running (make mongo-stop to stop it)."

stop-all: stop mongo-stop

status:
	@for name in frontend agent bank telephony; do \
	  if [ -f $(RUN)/$$name.pid ] && kill -0 $$(cat $(RUN)/$$name.pid) 2>/dev/null; then \
	    echo "$$name running pid=$$(cat $(RUN)/$$name.pid)"; \
	  else \
	    echo "$$name stopped"; \
	  fi; \
	done
	@docker compose -f $(ROOT)/docker-compose.yml ps || true

health:
	@curl -sf http://127.0.0.1:8780/health && echo " agent ok" || echo " agent down"
	@curl -sf http://127.0.0.1:8781/health && echo " bank ok" || echo " bank down"
	@curl -sf http://127.0.0.1:8782/health && echo " telephony ok" || echo " telephony down"
