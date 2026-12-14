# audit-catalog

Servicio de lectura y trazabilidad de OrderFlow. Consume los eventos de dominio desde RabbitMQ de forma
idempotente (índice único por `event_id`), construye la línea de tiempo de auditoría de cada orden y
administra atributos dinámicos de productos sin esquema rígido.

**Stack:** FastAPI · MongoDB · RabbitMQ

## Capas (Arquitectura Hexagonal + DDD)

El código vive en `src/audit_catalog/` (src layout estándar de Python) y se importa como
`audit_catalog.<capa>`. La estructura y las herramientas son las mismas de orders-inventory.

| Capa              | Responsabilidad                                                              |
|-------------------|------------------------------------------------------------------------------|
| `domain/`         | Entidades, value objects y errores de negocio. Python puro, sin logs.        |
| `application/`    | Casos de uso que dependen solo de puertos; identificador de correlación.     |
| `infrastructure/` | Adaptadores: API FastAPI, logs JSON y, desde la 3.2, MongoDB y el consumidor RabbitMQ. |

Dos pruebas de arquitectura (`tests/unit/architecture/`) hacen cumplir los límites:

- **`test_domain_purity.py`:** el dominio solo importa la librería estándar y a sí mismo, sin
  `logging` ni imports relativos.
- **`test_infrastructure_boundary.py`:** ni `domain` ni `application` importan el driver de
  MongoDB (`pymongo`, `motor`, `bson`), los clientes de RabbitMQ (`aio_pika`, `aiormq`, `pamqp`,
  `pika`) ni el framework web (`fastapi`, `starlette`, `pydantic`, `uvicorn`).

## API y observabilidad

```bash
make audit-api   # desde la raíz: http://localhost:8001/docs
```

Sin `make`, desde esta carpeta:
`uv run uvicorn audit_catalog.infrastructure.api.app:create_app --factory --port 8001`.

- `GET /health` responde `{"status": "ok"}`. Arrancar no abre conexiones a MongoDB ni a RabbitMQ,
  así que responde aunque estén caídos.
- Los logs salen en JSON, un objeto por línea y siempre en UTF-8 (también en Windows con la salida
  redirigida), con el mismo formato que orders-inventory: `timestamp`, `level`, `logger`,
  `message` y `request_id`. El nivel se lee de `LOG_LEVEL`.
- Cada petición registra `http.request.started` y `http.request.completed` y devuelve
  `X-Request-ID` (se acepta el del cliente si es seguro).

## Calidad

Mismos gates que orders-inventory, en local (`make lint`, `make test`) y en el CI: Ruff (lint y
formato), mypy `strict` y pytest con cobertura del 100% de líneas y ramas. `mutmut` ya está
configurado para el dominio (`[tool.mutmut]`); el paso de mutation testing del CI se suma cuando
el dominio tenga lógica propia, en la 3.2, porque mutmut se detiene si no hay nada que mutar.
