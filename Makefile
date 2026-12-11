# Comandos cortos de OrderFlow. Ejecutar desde la raíz del repositorio.

BACKEND := backend/orders-inventory backend/audit-catalog

# Las pruebas de integración leen puertos y credenciales de .env, igual que docker compose.
ifneq (,$(wildcard .env))
include .env
export
endif

.DEFAULT_GOAL := help
.PHONY: help up down migrate seed relay expire lint format test test-unit test-integration mutation

help: ## Lista los comandos disponibles
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-17s %s\n", $$1, $$2}'

up: ## Levanta PostgreSQL, MongoDB y RabbitMQ y espera a que estén healthy
	docker compose up -d --wait

down: ## Detiene la infraestructura (los volúmenes se conservan)
	docker compose down

migrate: ## Aplica las migraciones de orders-inventory a la base configurada en .env (POSTGRES_*)
	cd backend/orders-inventory && uv run alembic upgrade head

seed: ## Carga productos y stock de ejemplo en orders-inventory (repetible; requiere make migrate)
	cd backend/orders-inventory && uv run orders-inventory-seed

relay: ## Publica en RabbitMQ los eventos del outbox de orders-inventory (Ctrl+C para detener)
	cd backend/orders-inventory && uv run orders-inventory-relay

expire: ## Vence las órdenes impagas de orders-inventory y libera su stock (Ctrl+C para detener)
	cd backend/orders-inventory && uv run orders-inventory-expirer

lint: ## Ruff (lint y formato) y mypy en cada servicio
	@set -e; for svc in $(BACKEND); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run ruff check . && uv run ruff format --check . && uv run mypy); \
	done

format: ## Aplica las correcciones automáticas de Ruff y formatea el código
	@set -e; for svc in $(BACKEND); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run ruff check --fix . && uv run ruff format .); \
	done

test: ## Gate completo: unit + integración con cobertura 100% (requiere make up)
	@set -e; for svc in $(BACKEND); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run pytest); \
	done

test-unit: ## Solo pruebas unitarias en memoria, sin cobertura
	@set -e; for svc in $(BACKEND); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run pytest -m unit --no-cov); \
	done

test-integration: ## Solo pruebas contra los servicios reales (requiere make up)
	@set -e; for svc in $(BACKEND); do \
		echo "==> $$svc"; \
		(cd $$svc && uv run pytest -m integration --no-cov); \
	done

mutation: ## Mutation testing del dominio de orders-inventory (falla si sobrevive un mutante)
	bash scripts/check-mutation.sh backend/orders-inventory
