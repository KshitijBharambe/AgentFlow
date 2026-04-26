.PHONY: dev up down migrate seed api worker test lint format demo bench-load bench-acc

COMPOSE ?= docker compose -f deploy/docker-compose.yml --env-file deploy/.env

dev: up migrate seed
	@echo "AgentFlow up. API on $$(grep API_PORT deploy/.env | cut -d= -f2)"

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down -v

migrate:
	$(COMPOSE) run --rm api alembic upgrade head

seed:
	$(COMPOSE) run --rm api python -m app.cli seed-key --user-id demo

api:
	uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

worker:
	python -m app.workers.runner

test:
	pytest -q

lint:
	ruff check app tests

format:
	ruff format app tests

demo:
	python scripts/demo.py --api-key $(AF_KEY)

bench-load:
	k6 run benchmarks/load/dispatch.js \
		-e BASE_URL=http://localhost:8000 \
		-e API_KEY=$(AF_KEY) \
		--out json=benchmarks/reports/load_$$(date +%Y%m%d_%H%M%S).json

bench-acc:
	python benchmarks/accuracy/harness.py \
		--base-url http://localhost:8000 \
		--api-key $(AF_KEY) \
		--output benchmarks/reports/accuracy_$$(date +%Y%m%d_%H%M%S).json
