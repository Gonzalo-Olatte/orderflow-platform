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
├── services/
│   ├── orders-inventory/   Núcleo transaccional · FastAPI + PostgreSQL
│   └── audit-catalog/      Auditoría y catálogo · FastAPI + MongoDB
├── frontend/               Panel web · Angular + TypeScript
├── docs/
│   └── adr/                Decisiones de arquitectura
├── .env.example            Variables de entorno de referencia
└── README.md
```

| Componente | Responsabilidad |
|------------|-----------------|
| [`services/orders-inventory`](services/orders-inventory) | Stock, órdenes con `Idempotency-Key`, reservas con bloqueo transaccional y eventos de dominio. |
| [`services/audit-catalog`](services/audit-catalog) | Consumo idempotente de eventos, línea de tiempo de auditoría y catálogo con atributos dinámicos. |
| [`frontend`](frontend) | Catálogo con stock, gestión de órdenes y línea de tiempo de auditoría. |
| [`docs/adr`](docs/adr) | Registro de decisiones de arquitectura. |

## Flujo de ramas

`feature/<id>-<slug>` → `development` → `QA` → `master`

- `master`: versión estable y publicada.
- `QA`: validación integral previa a producción.
- `development`: integración de funcionalidades.

## Calidad de código

Cada servicio Python es un proyecto [uv](https://docs.astral.sh/uv/) independiente (Python 3.12) con su
`pyproject.toml` y `uv.lock`. Ruff hereda la configuración común de [`ruff.toml`](ruff.toml) y mypy corre en
modo `strict`. Desde la carpeta de cada servicio:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

## Configuración local

```bash
cp .env.example .env
```
