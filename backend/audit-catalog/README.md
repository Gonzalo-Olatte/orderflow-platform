# audit-catalog

Servicio de lectura y trazabilidad de OrderFlow. Consume los eventos de dominio desde RabbitMQ de forma
idempotente (índice único por `event_id`), construye la línea de tiempo de auditoría de cada orden y
administra atributos dinámicos de productos sin esquema rígido.

**Stack:** FastAPI · MongoDB · RabbitMQ
