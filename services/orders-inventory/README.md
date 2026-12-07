# orders-inventory

Núcleo transaccional de OrderFlow: gestión de stock, creación de órdenes con `Idempotency-Key`,
reserva y liberación de inventario con bloqueo transaccional y publicación de eventos de dominio.

**Stack:** FastAPI · PostgreSQL · SQLAlchemy 2 · Alembic · RabbitMQ

## Capas (Arquitectura Hexagonal + DDD)

| Capa                  | Responsabilidad                                                        |
|-----------------------|------------------------------------------------------------------------|
| `src/domain/`         | Entidades, value objects, agregados y eventos. Python puro.            |
| `src/application/`    | Casos de uso que dependen solo de puertos.                             |
| `src/infrastructure/` | Adaptadores: API FastAPI, repositorios SQLAlchemy, publicador RabbitMQ.|

Eventos publicados: `OrderCreated`, `OrderCancelled`, `StockAdjusted`.
