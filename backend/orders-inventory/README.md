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

## Carrito

El carrito (`Cart`) es el paso previo a la orden y **no reserva stock**: la reserva ocurre al
crear la orden. Está `ACTIVE` hasta que se compra (`CHECKED_OUT`, guarda la orden que generó) o
vence (`EXPIRED`). Dura 2 horas desde el último cambio del cliente; la capa de aplicación
elige la `CartPolicy` que aplica.

Cada ítem guarda el precio que vio el cliente. `checkout_cart` es todo o nada y sigue este orden:

1. Exige un carrito activo, vigente y con ítems.
2. Si algún precio cambió, lanza `CartPriceChangedError` con los cambios y no toca nada; el
   cliente acepta el precio nuevo (`accept_price`) y vuelve a intentar. Si el producto cambió
   de moneda, el precio nuevo se acepta solo cuando el carrito sigue teniendo una sola moneda;
   si no, el cliente quita ese producto.
3. Crea la orden y reserva el stock de todas las líneas (`place_order`).
4. Marca el carrito como comprado, previa comprobación de que la orden tiene exactamente sus
   ítems, cantidades y precios; así no se puede comprar dos veces ni con precios desactualizados.

Un carrito vencido responde siempre `CartExpiredError`, tanto si sigue `ACTIVE` con el plazo
cumplido como si ya se cerró como `EXPIRED`.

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
- **Retracto:** 10 días corridos por defecto (Ley 19.496, art. 3 bis), contados como los plazos
  legales chilenos (Código Civil, arts. 48 y 50): desde el día siguiente a la entrega, según la
  fecha local, hasta la medianoche del último día. `OrderPolicy` define los días (por ejemplo 90
  cuando no se envió la confirmación escrita del art. 12 A) y la zona horaria legal del cliente;
  para empresas chilenas es `America/Santiago`, incluidos sus cambios de horario. El retracto se
  acepta mientras `now < retract_until`, que se guarda en UTC.

Eventos publicados: `OrderCreated`, `OrderPaid`, `OrderCancelled`, `OrderDispatched`,
`OrderDelivered`, `OrderReturned`, `RefundRequested` y `StockAdjusted` (cada cambio de existencias:
ingreso, retiro, despacho y reingreso por retracto).
