# Comandos cortos de OrderFlow. Ejecutar desde la raíz del repositorio.

SERVICES := services/orders-inventory services/audit-catalog

# Las pruebas de integración leen puertos y credenciales de .env, igual que docker compose.
ifneq (,$(wildcard .env))
include .env
export
endif

.DEFAULT_GOAL := help
.PHONY: help up down lint format test test-unit test-integration

help: ## Lista los comandos disponibles
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-17s %s\n", $$1, $$2}'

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

test: ## Gate completo: unit + integración con cobertura 100% (requiere make up)
	@set -e; for svc in $(SERVICES); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run pytest); \
	done

test-unit: ## Solo pruebas unitarias en memoria, sin cobertura
	@set -e; for svc in $(SERVICES); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run pytest -m unit --no-cov); \
	done

test-integration: ## Solo pruebas contra los servicios reales (requiere make up)
	@set -e; for svc in $(SERVICES); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run pytest -m integration --no-cov); \
	done
