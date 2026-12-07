# Comandos cortos de OrderFlow. Ejecutar desde la raíz del repositorio.

SERVICES := services/orders-inventory services/audit-catalog

.DEFAULT_GOAL := help
.PHONY: help up down lint format test

help: ## Lista los comandos disponibles
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-8s %s\n", $$1, $$2}'

up: ## Levanta PostgreSQL, MongoDB y RabbitMQ y espera a que estén healthy
	docker compose up -d --wait

down: ## Detiene la infraestructura (los volúmenes se conservan)
	docker compose down

lint: ## Ruff (lint y formato) y mypy en cada servicio
	@set -e; for svc in $(SERVICES); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run ruff check . && uv run ruff format --check . && uv run mypy); \
	done

format: ## Aplica las correcciones automáticas de Ruff y formatea el código
	@set -e; for svc in $(SERVICES); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run ruff check --fix . && uv run ruff format .); \
	done

test: ## Ejecuta Pytest en cada servicio
	@set -e; for svc in $(SERVICES); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run pytest); \
	done
