# orders-inventory

Núcleo transaccional de OrderFlow: gestión de stock, creación de órdenes con `Idempotency-Key`,
reserva y liberación de inventario con bloqueo transaccional y publicación de eventos de dominio.

**Stack:** FastAPI · PostgreSQL · SQLAlchemy 2 · Alembic · RabbitMQ

## Capas (Arquitectura Hexagonal + DDD)

El código vive en `src/orders_inventory/` (src layout estándar de Python) y se importa como
`orders_inventory.<capa>`.

| Capa              | Responsabilidad                                                         |
|-------------------|-------------------------------------------------------------------------|
| `domain/`         | Entidades, value objects, agregados y eventos. Python puro.             |
| `application/`    | Casos de uso que dependen solo de puertos.                              |
| `infrastructure/` | Adaptadores: API FastAPI, repositorios SQLAlchemy, publicador RabbitMQ. |

Eventos publicados: `OrderCreated`, `OrderCancelled`, `StockAdjusted`.
