# Protocolo de la conexión en vivo (`/ws`)

audit-catalog expone `ws://<host>:8001/ws`. El panel abre una sola conexión por pestaña y, por
ella, cada vista se suscribe a lo que muestra. La decisión de usar WebSocket está en el
[ADR 0004](adr/0004-websocket-para-actualizaciones-en-vivo.md).

El WebSocket **solo avisa**: los comandos que cambian datos (crear, pagar, despachar o cancelar
órdenes) siguen por la API REST de orders-inventory con `Idempotency-Key`.

## Formato

Cada mensaje es un objeto JSON en un frame de **texto** (máximo 4096 bytes) con un campo `type`.
uvicorn acepta frames más grandes y el servidor los rechaza después de recibirlos; en producción se
limita también en uvicorn con `--ws-max-size 16384` (así lo levanta `make audit-api`).
Los campos desconocidos se rechazan. `id` es opcional en los mensajes del cliente (texto de 1 a
64 caracteres): la respuesta lo repite para que el cliente sepa a qué pedido responde.

## Canales

| `channel` | Con | Eventos que recibe |
|---|---|---|
| `order` | `order_id` (UUID; se acepta en mayúsculas o sin guiones y se normaliza) | `OrderCreated`, `OrderPaid`, `OrderCancelled`, `OrderDispatched`, `OrderDelivered`, `OrderReturned` y `RefundRequested` de esa orden |
| `stock` | — | `StockAdjusted` de todos los productos |

`ProductPriceChanged` no va a ningún canal todavía: llegará a los carritos por SKU en la 3.9.

## Cliente → servidor

| `type` | Campos | Respuesta |
|---|---|---|
| `subscribe` | `channel`, `order_id` (solo y siempre en `order`), `id` | `subscribed` o `error` |
| `unsubscribe` | igual que `subscribe` | `unsubscribed` (también si no estaba suscrito) |
| `ack` | `event_id` (UUID del último evento procesado), `id` | ninguna; el servidor lo valida y lo guarda solo mientras dure la conexión. La 3.9 decide su uso (la reanudación se pide con `resume` y el `event_id` que guarda el cliente) |
| `ping` | `id` | `pong` |

Suscribirse a una orden exige que la auditoría tenga al menos un evento de ella. Una orden recién
creada puede tardar unos segundos en tenerlo: ante `order_not_found` el panel reintenta la
suscripción a los 1, 2 y 4 s mientras muestra "aparecerán en unos segundos" (spec de UI §5.6).
Repetir una suscripción activa la confirma de nuevo sin volver a consultar la auditoría.

```json
{"type": "subscribe", "channel": "order", "order_id": "5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10", "id": "detalle"}
{"type": "subscribe", "channel": "stock", "id": "catalogo"}
{"type": "ack", "event_id": "42c84aa6-0703-4839-8c1c-81c5b872026c"}
{"type": "ping", "id": "hb-17"}
```

## Servidor → cliente

```json
{"type": "subscribed", "channel": "order", "order_id": "5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10", "id": "detalle"}
{"type": "unsubscribed", "channel": "stock", "order_id": null, "id": null}
{"type": "pong", "id": "hb-17"}
{"type": "error", "code": "order_not_found", "detail": "La auditoría no tiene eventos de esa orden: no existe o aún no llegan", "id": "detalle"}
{"type": "event", "channel": "stock", "order_id": null, "event": {
  "event_id": "42c84aa6-0703-4839-8c1c-81c5b872026c", "event_type": "StockAdjusted", "event_version": 1,
  "aggregate_id": "TSH-001", "position": 812, "occurred_at": "2026-12-17T18:42:46.413994Z",
  "correlation_id": "c0a8…", "payload": {"sku": "TSH-001", "change": 5, "on_hand": 25, "reserved": 3, "available": 22}}}
```

`event` trae los mismos campos que la línea de tiempo REST salvo `recorded_at`: el evento se
reenvía al llegar a RabbitMQ, sin esperar a que la auditoría lo guarde. `aggregate_id` es la orden
o, en `StockAdjusted`, el SKU.

### Códigos de error

Ningún error cierra la conexión. El `detail` nombra el campo con problemas, pero nunca repite el
valor recibido.

| `code` | Cuándo |
|---|---|
| `invalid_message` | No es JSON, no es un objeto, `type` desconocido, falta un campo, sobra uno o tiene otro tipo, o el frame es binario. |
| `message_too_large` | El mensaje supera 4096 bytes. |
| `order_not_found` | La auditoría no tiene eventos de esa orden: no existe o todavía no llegan. |
| `store_unavailable` | MongoDB no respondió (tope de 2 s) al validar la orden. Reintentar; el canal `stock` y el `ping` siguen funcionando. |
| `too_many_subscriptions` | La conexión ya tiene 50 suscripciones. |

## Heartbeat y cierres

- El cliente envía `ping` cada 15 s. Cualquier mensaje cuenta como señal de vida.
- Si el servidor no recibe nada en **45 s**, cierra con el código **4408**.
- Si un cliente acumula **500** mensajes sin poder enviarse (eventos o respuestas: no los está
  leyendo), el servidor lo cierra con **4429** sin esperar a vaciar la cola, en vez de retener
  memoria sin límite. Si tampoco acepta el frame de cierre en 5 s, corta la conexión.
- Del lado del cliente, un `pong` que no llega a tiempo pasa el indicador a "Reconectando…"
  (spec de UI §6).

## Garantías

- Un cliente recibe los eventos de sus canales en el orden en que la instancia los leyó de
  RabbitMQ, y solo los que llegan mientras está suscrito.
- Si la instancia se atrasa, los eventos esperan en su cola de RabbitMQ (como máximo 10 000; se
  descartan los más antiguos), no en la memoria del proceso.
- No hay entrega garantizada: si RabbitMQ, la instancia o el navegador se desconectan, los eventos
  publicados mientras tanto no se reenvían. La 3.9 agrega `resume` con el último `event_id`. La
  fuente de verdad sigue siendo REST: al reconectar, la vista vuelve a leer su dato.
- Si RabbitMQ se cae, la conexión sigue abierta (responde `ping` y acepta suscripciones) y la
  instancia vuelve a conectarse sola con una espera creciente de 1 a 30 s.
