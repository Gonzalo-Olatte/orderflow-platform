# Comandos cortos de OrderFlow. Ejecutar desde la raíz del repositorio.

BACKEND := backend/orders-inventory backend/audit-catalog

# uv carga .env (puertos y credenciales) en cada `uv run`. No se usa `include .env`: make
# cortaría una contraseña en el primer # y expandiría los $. La ruta es relativa a cada servicio.
ifneq (,$(wildcard .env))
export UV_ENV_FILE := ../../.env
endif

.DEFAULT_GOAL := help
.PHONY: help up down migrate seed api audit-api consume relay expire reconcile verify-catalog verify-brand verify-live lint format test test-unit test-integration e2e security mutation panel-install panel panel-lint panel-test panel-e2e panel-api

help: ## Lista los comandos disponibles
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-17s %s\n", $$1, $$2}'

up: ## Levanta PostgreSQL, MongoDB y RabbitMQ y espera a que estén healthy
	docker compose up -d --wait

down: ## Detiene la infraestructura (los volúmenes se conservan)
	docker compose down

migrate: ## Aplica las migraciones de orders-inventory y crea el tenant si falta (base de .env, POSTGRES_*)
	cd backend/orders-inventory && uv run alembic upgrade head && uv run orders-inventory-tenant

seed: ## Carga los productos de ejemplo: stock en orders-inventory, foto y atributos en audit-catalog (repetible; requiere make migrate)
	cd backend/orders-inventory && uv run orders-inventory-seed
	cd backend/audit-catalog && uv run audit-catalog-seed

api: ## Levanta la API de orders-inventory en http://localhost:8000/docs (Ctrl+C para detener)
	cd backend/orders-inventory && uv run uvicorn orders_inventory.infrastructure.api.app:create_app --factory

audit-api: ## Levanta la API de audit-catalog en http://localhost:8001/docs (Ctrl+C para detener)
	cd backend/audit-catalog && uv run uvicorn audit_catalog.infrastructure.api.app:create_app --factory --port 8001 --ws-max-size 16384

consume: ## Registra en MongoDB los eventos que llegan a RabbitMQ (Ctrl+C para detener)
	cd backend/audit-catalog && uv run audit-catalog-consumer

relay: ## Publica en RabbitMQ los eventos del outbox de orders-inventory (Ctrl+C para detener)
	cd backend/orders-inventory && uv run orders-inventory-relay

expire: ## Vence las órdenes impagas de orders-inventory y libera su stock (Ctrl+C para detener)
	cd backend/orders-inventory && uv run orders-inventory-expirer

reconcile: ## Registra los cobros de la pasarela que orders-inventory no alcanzó a guardar (Ctrl+C para detener)
	cd backend/orders-inventory && uv run orders-inventory-reconciler

verify-catalog: ## Recorre el catálogo de audit-catalog: CRUD, tipos y MongoDB/RabbitMQ caídos
	docker compose up -d --wait
	cd backend/audit-catalog && uv run python -m scripts.verify_catalog

verify-brand: ## Recorre la marca por tenant: valores por defecto, validación y MongoDB/RabbitMQ caídos
	docker compose up -d --wait
	cd backend/audit-catalog && uv run python -m scripts.verify_brand

verify-live: ## Recorre /ws de audit-catalog: protocolo, carrito, dos instancias, reanudación, caídas
	docker compose up -d --wait
	cd backend/audit-catalog && uv run python -m scripts.verify_live

lint: ## Ruff (lint y formato) y mypy en cada servicio y en las pruebas de extremo a extremo
	@set -e; for svc in $(BACKEND) e2e; do \
		echo "==> $$svc"; \
		(cd $$svc && uv run --no-env-file ruff check . && uv run --no-env-file ruff format --check . && uv run --no-env-file mypy); \
	done

format: ## Aplica las correcciones automáticas de Ruff y formatea el código
	@set -e; for svc in $(BACKEND) e2e; do \
		echo "==> $$svc"; \
		(cd $$svc && uv run --no-env-file ruff check --fix . && uv run --no-env-file ruff format .); \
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

e2e: ## De punta a punta: línea de tiempo con caídas y avisos en vivo, con vencimiento (requiere make up)
	cd e2e && $(if $(wildcard .env),UV_ENV_FILE=../.env) uv run pytest -m e2e

security: ## Vulnerabilidades conocidas y ataques a los servicios reales, con resumen (requiere make up)
	bash scripts/security.sh

mutation: ## Mutation testing del dominio de cada servicio (falla si sobrevive un mutante)
	@set -e; for svc in $(BACKEND); do \
		echo "==> $$svc"; \
		bash scripts/check-mutation.sh $$svc; \
	done

panel-install: ## Instala las dependencias del panel desde su lockfile (requiere Node, ver frontend/README.md)
	cd frontend && npm ci

panel: ## Levanta el panel en http://localhost:4200 con sus cuatro remotos (Ctrl+C para detener)
	cd frontend && npm run dev

panel-api: ## Genera el cliente TypeScript del panel desde las dos APIs (tras cambiar una ruta o un esquema)
	cd frontend && npm run api:generate

panel-lint: ## Prettier y ESLint del panel, con los límites entre micro frontends
	cd frontend && npm run format:check && npm run lint

panel-test: ## ng test de cada proyecto del panel con cobertura 100%
	cd frontend && npm test

panel-e2e: ## Construye el panel y lo recorre con Playwright, también con un remoto caído
	cd frontend && npm run build && npx playwright install chromium && npm run e2e
