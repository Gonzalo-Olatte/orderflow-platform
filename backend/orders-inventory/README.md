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

## Ciclo de vida de la orden

Pensado para una tienda online en Chile. Los plazos viven en `OrderPolicy` (configurable por
cliente) y el instante actual llega como parámetro, siempre con zona horaria.

| Estado              | Significado                                  | Stock                |
|---------------------|----------------------------------------------|----------------------|
| `PENDING_PAYMENT`   | Creada; espera el pago (20 minutos)          | Reservado            |
| `AWAITING_DISPATCH` | Pagada; espera el despacho                   | Reservado            |
| `IN_DISPATCH`       | Entregada al courier                         | Descontado           |
| `DELIVERED`         | Recibida; corre el plazo de retracto         | Descontado           |
| `RETURNED`          | Devuelta por derecho a retracto              | Reingresado          |
| `CANCELLED`         | Pago rechazado o vencido, cliente o tienda   | Liberado             |

- **Pago:** se acepta mientras la orden espera el pago y antes de `pay_until`. Un pago que llega
  tarde, o un segundo pago sobre una orden ya pagada, no cambia el estado y pide su reembolso
  (`RefundRequested`). Repetir la confirmación del pago ya aplicado no hace nada; descartar
  reintentos de un pago devuelto le corresponde a la capa de aplicación (por referencia de pago).
- **Cancelación:** desde `PENDING_PAYMENT` o `AWAITING_DISPATCH`; si la orden estaba pagada,
  también pide el reembolso.
- **Retracto:** 10 días desde la entrega por defecto (Ley 19.496, art. 3 bis). El plazo se
  configura en `OrderPolicy`, por ejemplo 90 días cuando no se envió la confirmación escrita del
  art. 12 A. Simplificación actual: el plazo vence en el mismo instante de la entrega, 10 días
  después; el Código Civil (arts. 48 y 50) cuenta los plazos legales de días hasta la medianoche
  del último día, así que ajustar el corte a la medianoche en hora de Chile queda pendiente.

Eventos publicados: `OrderCreated`, `OrderPaid`, `OrderCancelled`, `OrderDispatched`,
`OrderDelivered`, `OrderReturned`, `RefundRequested` y `StockAdjusted` (cada cambio de existencias:
ingreso, retiro, despacho y reingreso por retracto).
