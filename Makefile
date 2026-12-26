SHELL := /bin/bash
.PHONY: help setup up workspace check-ai logs down reset test lint check-infra aws-secret

help: ## show this list
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/'

setup: ## make .env, or fill in what is missing in it (never changes a secret that is there)
	@python3 local/setup.py

up: ## build and start everything
	docker compose up --build --detach
	@docker compose run --rm --no-deps worker python -m app.cli wait

workspace: ## make a workspace and print your invitation link
	docker compose run --rm --env DB_PASSWORD=local-owner migrate python -m app.cli create-workspace "My company" "Me" --examples

check-ai: ## ask each AI model you set up one tiny question, to see whether the keys work
	docker compose run --rm --no-deps worker python -m app.cli check-ai

logs: ## follow the logs of the three services
	docker compose logs --follow api guard worker

down: ## stop everything, keep the data
	docker compose down

reset: ## stop everything and delete the local data
	docker compose down --volumes

test: ## run the backend tests (needs Postgres with pgvector; `docker compose up postgres` is enough)
	cd backend && TEST_PG_PORT=$${TEST_PG_PORT:-15432} TEST_PG_PASSWORD=$${TEST_PG_PASSWORD:-local-admin} uv run pytest

lint: ## check the code without running it
	cd backend && uv run ruff check . && uv run ruff format --check .
	cd console && npm run typecheck

check-infra: ## check the AWS setup without touching AWS
	infra/check.sh

aws-secret: ## enter a key on AWS without it landing in your shell history: make aws-secret NAME=anthropic-api-key
	@read -rsp "Value for agent-desk/$(NAME): " v && echo && printf '%s' "$$v" | \
	  aws secretsmanager put-secret-value --secret-id "agent-desk/$(NAME)" --secret-string file:///dev/stdin --query Name --output text
