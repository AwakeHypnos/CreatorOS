.PHONY: install dev-api dev-web test test-backend test-web compose-up compose-down

install:
	uv sync --project backend --all-groups
	pnpm install

dev-api:
	uv run --project backend uvicorn creatoros.bootstrap.api:app --reload --app-dir backend/src

dev-web:
	pnpm dev:web

test: test-backend test-web

test-backend:
	uv run --project backend pytest backend/tests

test-web:
	pnpm test:web

compose-up:
	docker compose -f infra/compose/compose.yaml up --build

compose-down:
	docker compose -f infra/compose/compose.yaml down
