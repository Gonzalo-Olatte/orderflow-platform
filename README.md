# OrderFlow

Plataforma distribuida de gestión de órdenes, inventario y auditoría de eventos construida con
microservicios (FastAPI, PostgreSQL, MongoDB, RabbitMQ y Angular), aplicando DDD, Arquitectura
Hexagonal y principios SOLID.

Simula el núcleo de operaciones de un retail/fintech: procesa órdenes garantizando consistencia de stock
bajo concurrencia (sin sobreventa ni órdenes duplicadas) y mantiene trazabilidad completa de eventos con
persistencia políglota.

## Estructura del repositorio

```text
orderflow-platform/
├── backend/                Servicios del backend (uno por proyecto Python)
│   ├── orders-inventory/   Núcleo transaccional · FastAPI + PostgreSQL
│   └── audit-catalog/      Auditoría y catálogo · FastAPI + MongoDB
├── e2e/                    Prueba de extremo a extremo de los dos servicios juntos
├── frontend/               Panel web · Angular + TypeScript
├── docs/
│   └── adr/                Decisiones de arquitectura
├── docker-compose.yml      PostgreSQL, MongoDB y RabbitMQ
├── Makefile                Comandos up, down, lint, format y test
├── ruff.toml               Configuración común de Ruff
├── .env.example            Variables de entorno de referencia
└── README.md
```

| Componente | Responsabilidad |
|------------|-----------------|
| [`backend/orders-inventory`](backend/orders-inventory) | Stock, órdenes con `Idempotency-Key`, reservas con bloqueo transaccional y eventos de dominio. |
| [`backend/audit-catalog`](backend/audit-catalog) | Consumo idempotente de eventos, línea de tiempo de auditoría, catálogo con atributos dinámicos y marca de cada tenant. |
| [`frontend`](frontend) | Panel de micro frontends: un shell y un remoto por vista (catálogo, carrito, órdenes y auditoría). |
| [`docs/adr`](docs/adr) | Registro de decisiones de arquitectura. |

## Flujo de ramas

`feature/<id>-<slug>` → `development` → `QA` → `master`

- `master`: versión estable y publicada.
- `QA`: validación integral previa a producción.
- `development`: integración de funcionalidades.

Las tres ramas están protegidas con el ruleset de GitHub versionado en
[`.github/rulesets/ramas-protegidas.json`](.github/rulesets/ramas-protegidas.json), sin excepciones para nadie:

- Todo cambio entra por Pull Request; no se permiten pushes directos.
- El check `CI` (flujo de ramas, Ruff, mypy, Pytest y pruebas del panel con cobertura 100%) debe estar en verde y la rama, al día con su destino.
- Las conversaciones de revisión deben quedar resueltas.
- No se permite force-push ni borrar la rama.
- Métodos de merge: squash para `feature/` y `fix/`; merge commit para promover `development` → `QA` → `master`.

Cada rama protegida solo acepta Pull Requests desde su origen permitido. El job `Flujo de ramas` del CI lo
valida con [`scripts/check-branch-flow.sh`](scripts/check-branch-flow.sh) y, si no se cumple, el check `CI`
queda en rojo y el PR no se puede integrar:

| Destino       | Acepta PR desde                                                        |
|---------------|------------------------------------------------------------------------|
| `master`      | `QA` y `hotfix/<clickup-id>-<slug>`                                    |
| `QA`          | `development` y `master` (devolver un hotfix)                          |
| `development` | `feature/<clickup-id>-<slug>`, `fix/<clickup-id>-<slug>` y `QA` (devolver un hotfix) |

Un hotfix nace desde `master`, entra a `master` por PR y luego se sincroniza hacia atrás:
`master` → `QA` → `development`.

## Comandos

El `Makefile` de la raíz agrupa las tareas habituales (requiere `make`, `docker` y `uv`):

| Comando                 | Qué hace                                                                 |
|-------------------------|--------------------------------------------------------------------------|
| `make up`               | Levanta PostgreSQL, MongoDB y RabbitMQ y espera a que estén healthy.     |
| `make down`             | Detiene la infraestructura (los volúmenes se conservan).                 |
| `make migrate`          | Aplica las migraciones de PostgreSQL a la base configurada en `.env` y crea el tenant si falta. |
| `make seed`             | Carga los productos de ejemplo: stock, foto y atributos (repetible; requiere `make migrate`). |
| `make api`              | Levanta la API en <http://localhost:8000/docs> (requiere `make migrate`). |
| `make audit-api`        | Levanta la API de audit-catalog en <http://localhost:8001/docs>.         |
| `make consume`          | Registra en MongoDB los eventos que llegan a RabbitMQ, una sola vez cada uno. |
| `make relay`            | Publica en RabbitMQ los eventos pendientes del outbox.                   |
| `make expire`           | Vence las órdenes impagas y libera su stock (admite varias instancias).  |
| `make reconcile`        | Termina los pagos que quedaron a medias (varias instancias).             |
| `make lint`             | Ruff (lint y formato) y mypy en cada servicio y en `e2e/`.               |
| `make format`           | Aplica las correcciones automáticas de Ruff y formatea el código.        |
| `make test`             | Gate completo: unit + integración con cobertura 100% (requiere `make up`). |
| `make test-unit`        | Solo pruebas unitarias en memoria.                                       |
| `make test-integration` | Solo pruebas contra los servicios reales (requiere `make up`).           |
| `make e2e`              | Crea y cancela una orden con los procesos reales de ambos servicios y verifica su línea de tiempo, también con PostgreSQL, RabbitMQ y MongoDB caídos (requiere `make up`). |
| `make security`         | Vulnerabilidades conocidas y ataques a los servicios reales, con un resumen por categoría ([`docs/security.md`](docs/security.md); requiere `make up`). |
| `make mutation`         | Mutation testing del dominio de cada servicio; falla si sobrevive un mutante. |
| `make panel-install`    | Instala las dependencias del panel ([requiere Node](frontend/README.md#instalar-node)). |
| `make panel`            | Levanta el panel en <http://localhost:4200> con sus cuatro remotos.      |
| `make panel-api`        | Genera el cliente TypeScript del panel desde las dos APIs.               |
| `make panel-lint`       | Prettier y ESLint del panel, con los límites entre micro frontends.      |
| `make panel-test`       | `ng test` de cada proyecto del panel con cobertura 100%.                 |
| `make panel-e2e`        | Construye el panel y lo recorre con Playwright, también con un remoto caído. |

`make` sin argumentos muestra esta lista. Cada comando se detiene en el primer servicio que falla.

## Calidad de código

Cada servicio Python es un proyecto [uv](https://docs.astral.sh/uv/) independiente (Python 3.12) con su
`pyproject.toml` y `uv.lock`. Ruff hereda la configuración común de [`ruff.toml`](ruff.toml) y mypy corre en
modo `strict`. `make lint` y `make test` recorren todos los servicios; para uno solo, desde su carpeta:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run --env-file ../../.env pytest
```

Ningún cambio se promueve si falla una prueba o si la cobertura de líneas y ramas baja del 100%.
Detalle en [`docs/testing.md`](docs/testing.md).

## Configuración local

```bash
cp .env.example .env
```

Los comandos de `make` cargan `.env`. Sin `make` (por ejemplo, en Windows), lo mismo con `uv` desde
`backend/orders-inventory`:

```bash
uv run --env-file ../../.env alembic upgrade head            # make migrate, paso 1
uv run --env-file ../../.env orders-inventory-tenant         # make migrate, paso 2
uv run --env-file ../../.env orders-inventory-seed           # make seed, paso 1
uv run --env-file ../../.env uvicorn orders_inventory.infrastructure.api.app:create_app --factory  # make api
uv run --env-file ../../.env orders-inventory-relay          # make relay
uv run --env-file ../../.env orders-inventory-expirer        # make expire
uv run --env-file ../../.env orders-inventory-reconciler     # make reconcile
```

Y desde `backend/audit-catalog`:

```bash
uv run --env-file ../../.env uvicorn audit_catalog.infrastructure.api.app:create_app --factory --port 8001 --ws-max-size 16384  # make audit-api
uv run --env-file ../../.env audit-catalog-consumer          # make consume
uv run --env-file ../../.env audit-catalog-seed              # make seed, paso 2
```

Y desde `e2e/` (levanta por su cuenta los procesos de ambos servicios):

```bash
uv run --env-file ../.env pytest -m e2e                      # make e2e
```

Y desde la raíz, en Git Bash: `bash scripts/security.sh` (`make security`).

Un valor con `#`, `$` o espacios va entre comillas simples en `.env`: `POSTGRES_PASSWORD='a#b$c'`.

## Infraestructura local

`docker-compose.yml` levanta los servicios de infraestructura con healthchecks. Puertos y credenciales
se leen desde `.env`, y los puertos se publican solo en `127.0.0.1`.

```bash
docker compose up -d --wait   # espera a que los tres servicios estén healthy
docker compose ps             # estado y puertos
docker compose down           # detiene (añade -v para borrar los volúmenes)
```

| Servicio   | Imagen                            | Puerto (`.env`)                                  | Uso                                  |
|------------|-----------------------------------|--------------------------------------------------|--------------------------------------|
| PostgreSQL | `postgres:17-alpine`              | `POSTGRES_PORT` (5432)                           | Stock y órdenes (`orders-inventory`) |
| MongoDB    | `mongo:8.0`                       | `MONGO_PORT` (27017)                             | Auditoría, catálogo y marcas (`audit-catalog`) |
| RabbitMQ   | `rabbitmq:4.1-management-alpine`  | `RABBITMQ_PORT` (5672), `RABBITMQ_MANAGEMENT_PORT` (15672) | Eventos de dominio           |

Panel de gestión de RabbitMQ: <http://localhost:15672> (usuario y contraseña de `.env`).

Si un puerto ya está ocupado en tu máquina, cámbialo en `.env` (por ejemplo `POSTGRES_PORT=5433`).
