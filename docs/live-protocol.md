# Protocolo de la conexión en vivo (`/ws`)

audit-catalog expone `ws://<host>:8001/ws`. El panel abre una sola conexión por pestaña y, por
ella, cada vista se suscribe a lo que muestra. La decisión de usar WebSocket está en el
[ADR 0004](adr/0004-websocket-para-actualizaciones-en-vivo.md); la de reanudar desde el historial de
cada instancia, en el [ADR 0005](adr/0005-reanudacion-del-canal-en-vivo.md).

El WebSocket **solo avisa**: los comandos que cambian datos (crear, pagar, despachar o cancelar
órdenes, aceptar un precio, comprar el carrito) siguen por la API REST de orders-inventory con
`Idempotency-Key`. El checkout sigue siendo la garantía (revalida precio y stock): los avisos del
carrito evitan que el cliente se entere recién al pagar.

## Formato

Cada mensaje es un objeto JSON en un frame de **texto** (máximo 12 288 bytes: cabe un `resume`
con 50 suscripciones y un carrito de 150 SKU) con un campo `type`. uvicorn acepta frames más
grandes y el servidor los rechaza después de recibirlos; en producción se limita también en uvicorn
con `--ws-max-size 16384` (así lo levanta `make audit-api`). Los campos desconocidos se rechazan.
`id` es opcional en los mensajes del cliente (texto de 1 a 64 caracteres): la respuesta lo repite
para que el cliente sepa a qué pedido responde.

## Canales

| `channel` | Con | Recibe |
|---|---|---|
| `order` | `order_id` (UUID; se acepta en mayúsculas o sin guiones y se normaliza) | `event` con `OrderCreated`, `OrderPaid`, `OrderCancelled`, `OrderDispatched`, `OrderDelivered`, `OrderReturned` y `RefundRequested` de esa orden |
| `stock` | — | `event` con los `StockAdjusted` de todos los productos |
| `cart` | `skus`: los SKU del carrito (1 a 150; se normalizan a mayúsculas y se ignoran los repetidos) | `price_changed` y `stock_changed` de esos SKU |

Una conexión tiene a lo sumo una suscripción por orden, una al stock y una al carrito. El carrito
cuenta como **una** suscripción, tenga los SKU que tenga.

## Cliente → servidor

| `type` | Campos | Respuesta |
|---|---|---|
| `subscribe` | `channel`, `order_id` (solo y siempre en `order`), `skus` (solo y siempre en `cart`), `id` | `subscribed` o `error` |
| `unsubscribe` | `channel`, `order_id` (solo y siempre en `order`), `id` | `unsubscribed` (también si no estaba suscrito) |
| `resume` | `event_id` (el último evento recibido), `channel` (opcional: por dónde llegó, `order`, `stock` o `cart`), `subscriptions` (las que tenía, de 1 a 50, cada una con `channel` y `order_id` o `skus`), `id` | `resumed` y los eventos perdidos, o `error` |
| `ack` | `event_id` (UUID del último evento procesado), `id` | ninguna; el servidor lo valida, lo guarda mientras dure la conexión y lo registra en sus logs. No interviene en la reanudación: el cliente puede volver por otra instancia, así que es él quien guarda su último `event_id` |
| `ping` | `id` | `pong` |

- **Orden:** suscribirse exige que la auditoría tenga al menos un evento de ella. Una orden recién
  creada puede tardar unos segundos en tenerlo: ante `order_not_found` el panel reintenta la
  suscripción a los 1, 2 y 4 s mientras muestra "aparecerán en unos segundos" (spec de UI §5.6).
  Repetir una suscripción activa la confirma de nuevo sin volver a consultar la auditoría.
- **Carrito:** al agregar o quitar productos, el panel vuelve a enviar `subscribe` con `channel`
  `cart` y la lista completa de SKU: reemplaza a la anterior, y los SKU que siguen en el carrito no
  pierden ningún aviso. Con el carrito vacío o comprado envía `unsubscribe` con `channel` `cart`.

```json
{"type": "subscribe", "channel": "order", "order_id": "5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10", "id": "detalle"}
{"type": "subscribe", "channel": "stock", "id": "catalogo"}
{"type": "subscribe", "channel": "cart", "skus": ["TSH-001", "MUG-002"], "id": "carrito"}
{"type": "unsubscribe", "channel": "cart"}
{"type": "resume", "event_id": "42c84aa6-0703-4839-8c1c-81c5b872026c", "channel": "stock", "id": "volver",
 "subscriptions": [{"channel": "order", "order_id": "5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10"},
                   {"channel": "cart", "skus": ["TSH-001", "MUG-002"]}]}
{"type": "ack", "event_id": "42c84aa6-0703-4839-8c1c-81c5b872026c"}
{"type": "ping", "id": "hb-17"}
```

## Servidor → cliente

```json
{"type": "subscribed", "channel": "order", "order_id": "5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10", "id": "detalle"}
{"type": "subscribed", "channel": "cart", "order_id": null, "skus": ["MUG-002", "TSH-001"], "id": "carrito"}
{"type": "unsubscribed", "channel": "stock", "order_id": null, "id": null}
{"type": "pong", "id": "hb-17", "server_time": "2026-12-17T18:42:47.021300Z"}
{"type": "error", "code": "order_not_found", "detail": "La auditoría no tiene eventos de esa orden: no existe o aún no llegan", "id": "detalle"}
{"type": "event", "channel": "stock", "order_id": null, "event": {
  "event_id": "42c84aa6-0703-4839-8c1c-81c5b872026c", "event_type": "StockAdjusted", "event_version": 1,
  "aggregate_id": "TSH-001", "position": 812, "occurred_at": "2026-12-17T18:42:46.413994Z",
  "correlation_id": "c0a8…", "payload": {"sku": "TSH-001", "change": 5, "on_hand": 25, "reserved": 3, "available": 22}}}
{"type": "price_changed", "sku": "TSH-001", "event_id": "9e1d…", "position": 813,
 "occurred_at": "2026-12-17T18:43:10.002110Z", "old_price": "10000", "old_currency": "CLP",
 "new_price": "12000", "new_currency": "CLP"}
{"type": "stock_changed", "sku": "MUG-002", "event_id": "b7c2…", "position": 814,
 "occurred_at": "2026-12-17T18:43:15.540012Z", "available": 1}
{"type": "resumed", "complete": true, "replayed": 2, "id": "volver",
 "subscriptions": [{"channel": "order", "order_id": "5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10"},
                   {"channel": "cart", "order_id": null, "skus": ["MUG-002", "TSH-001"]}]}
```

- `event` trae los mismos campos que la línea de tiempo REST salvo `recorded_at`: el evento se
  reenvía al llegar a RabbitMQ, sin esperar a que la auditoría lo guarde. `aggregate_id` es la
  orden o, en `StockAdjusted`, el SKU.
- `price_changed` sale de `ProductPriceChanged` y `stock_changed` de `StockAdjusted`. `available`
  es lo disponible para nuevas órdenes; el panel compara con la cantidad del carrito (la conoce él,
  no el servidor) y avisa si ya no alcanza (spec de UI §5.2). Un cliente suscrito al stock y a un
  carrito con ese SKU recibe el ajuste dos veces: como `event` del canal `stock` y como
  `stock_changed` del carrito.
- Cada `event`, `price_changed` y `stock_changed` trae su `event_id`: el cliente guarda el último
  que recibió, de cualquier canal, y por cuál llegó (`order` o `stock` según el `channel` del
  `event`; `cart` en los avisos del carrito), para reanudar.
- Un mismo evento puede llegar también por REST: el panel descarta por `event_id` lo que ya tiene.
- `pong` trae `server_time`: el panel calcula con él la diferencia entre su reloj y el del
  servidor para las cuentas regresivas.

### Códigos de error

Ningún error cierra la conexión. El `detail` nombra el campo con problemas, pero nunca repite el
valor recibido.

| `code` | Cuándo |
|---|---|
| `invalid_message` | No es JSON, no es un objeto, `type` desconocido, falta un campo, sobra uno o tiene otro tipo, un SKU no es válido, `resume` repite una suscripción, o el frame es binario. |
| `message_too_large` | El mensaje supera 12 288 bytes. |
| `order_not_found` | La auditoría no tiene eventos de esa orden: no existe o todavía no llegan. En `resume`, ninguna suscripción queda activa. |
| `store_unavailable` | MongoDB no respondió (tope de 2 s) al validar una orden. Reintentar; el stock, el carrito y el `ping` siguen funcionando. En `resume`, ninguna suscripción queda activa. |
| `too_many_subscriptions` | La conexión ya tiene 50 suscripciones, o un `resume` pide más. |
| `resume_not_allowed` | `resume` llegó cuando la conexión ya tenía suscripciones: va primero, en una conexión nueva. |

## Reanudación

Al reconectar (spec de UI §6), el panel abre una conexión nueva y envía **un** `resume` con el
último `event_id` que recibió, el canal por el que le llegó y todas las suscripciones que tenía,
antes de cualquier otro `subscribe`. Cualquier instancia de audit-catalog sirve. Si nunca recibió un
evento (no tiene `event_id`), no reanuda: se suscribe con `subscribe` y lee por REST.

El canal importa en un caso: un `StockAdjusted` se entrega primero por `stock` y después, como
`stock_changed`, por el carrito. Si la conexión se cortó entre las dos entregas, el cliente tiene
ese `event_id` pero le falta el aviso del carrito; con `"channel": "stock"` el servidor lo reenvía
también. Sin `channel`, reenvía solo lo posterior a `event_id`.

1. El servidor valida el mensaje y las órdenes (como en `subscribe`). Si algo falla responde
   `error` y no suscribe nada: el panel puede reintentar o suscribirse una por una.
2. Sin ceder el control entre medio, busca en los eventos recientes que leyó la instancia los
   posteriores a `event_id` que van a esas suscripciones, activa las suscripciones y encola
   `resumed` seguido de esos eventos, en el orden en que se publicaron. Lo que llega después va
   detrás. Así ningún evento se pierde ni llega dos veces.
3. `resumed` dice si la reanudación fue completa:
   - `complete: true`: `replayed` eventos siguen a `resumed` y el panel no necesita volver a leer
     nada por REST.
   - `complete: false`: la instancia no sabe qué se perdió el cliente. Las suscripciones quedan
     activas igual, sin reenviar nada, y el panel vuelve a leer por REST el dato de cada vista
     (como en la 3.8, pero ya suscrito, así que no se pierde lo que llegue mientras lee).

`complete` es `false` cuando la instancia:

- no conserva ese `event_id`: guarda los últimos **10 000** eventos que leyó; uno anterior, uno que
  nunca leyó (la instancia arrancó después) o un `event_id` inventado no sirven;
- perdió su conexión con RabbitMQ después de ese evento, o la tiene caída ahora: lo publicado
  durante el corte no le llega, así que mientras dura no reanuda y al reconectar olvida todo lo
  anterior. Entre el corte y el momento en que la instancia lo detecta (al instante si se cierra
  el socket; hasta el heartbeat de AMQP si la red queda colgada) aún responde `complete: true`;
- tendría que reenviar más de **200** eventos (por debajo del tope de 500 mensajes pendientes,
  para que el reenvío nunca cierre la conexión con 4429).

Por qué funciona en cualquier instancia y no se usa `position`: está en el
[ADR 0005](adr/0005-reanudacion-del-canal-en-vivo.md).

## Cuentas regresivas

Las calcula el navegador; el servidor no envía un mensaje por segundo.

- **Carrito (2 h desde el último cambio):** desde `expires_at` de `GET /carts/{id}` y de cada
  respuesta que modifica el carrito. Los avisos del carrito no lo modifican, así que no cambian el
  plazo.
- **Pago (20 min):** desde `pay_until` de la orden (`POST /orders`, `GET /orders/{id}` y el payload
  de `OrderCreated`). Cuando vence sin pago, el job de vencimiento (2.11) la cancela y llega
  `OrderCancelled` con `reason: "PAYMENT_EXPIRED"` por el canal de la orden: el panel deja de contar
  y muestra el estado nuevo, sin esperar a su propio reloj.
- **Reloj:** con cada `pong` (cada 15 s) el panel corrige la diferencia con `server_time`; con
  cada evento de la orden, vuelve a leer su estado si cambió.

## Heartbeat y cierres

- El cliente envía `ping` cada 15 s. Cualquier mensaje cuenta como señal de vida.
- Si el servidor no recibe nada en **45 s**, cierra con el código **4408**.
- Si un cliente acumula **500** mensajes sin poder enviarse (eventos o respuestas: no los está
  leyendo), el servidor lo cierra con **4429** sin esperar a vaciar la cola, en vez de retener
  memoria sin límite. Si tampoco acepta el frame de cierre en 5 s, corta la conexión.
- Del lado del cliente, un `pong` que no llega a tiempo pasa el indicador a "Reconectando…"
  (spec de UI §6). Tras cualquier cierre, el cliente reconecta y envía `resume`.

## Escalado

Cada instancia de la API lee los eventos de su propia cola `audit-catalog.live.<id>`: exclusiva,
no durable y enlazada a `orders-inventory.#` en el mismo exchange que la cola durable de auditoría
`audit-catalog.events`. Con N instancias, cada evento llega a las N colas en vivo y una sola vez a
la de auditoría, que no pierde nada. Un balanceador puede mandar a cada cliente a cualquier
instancia, sin afinidad: la reanudación funciona en otra instancia distinta de la anterior.

## Garantías y límites

- Un cliente recibe los eventos de sus suscripciones en el orden en que se publicaron, sin
  duplicados dentro de cada canal.
- Una reentrega de RabbitMQ de un evento que la instancia ya repartió no se entrega de nuevo.
- Si la instancia se atrasa, los eventos esperan en su cola de RabbitMQ (como máximo 10 000; se
  descartan los más antiguos), no en la memoria del proceso. Si se llegara a descartar alguno, la
  instancia no lo sabe: ni las conexiones abiertas ni un `resume` (que respondería `complete: true`
  con un hueco) se enteran. La fuente de verdad sigue siendo REST.
- Las conexiones que siguen abiertas durante un corte de RabbitMQ no reciben lo publicado en ese
  intervalo, y el servidor no se lo avisa (igual que en la 3.8): solo un `resume` posterior
  responde `complete: false`. Avisarles está pendiente de decidir.
- Si RabbitMQ se cae, la conexión sigue abierta (responde `ping` y acepta suscripciones) y la
  instancia vuelve a conectarse sola con una espera creciente de 1 a 30 s.
- `stock_changed` solo refleja `StockAdjusted`: ajustes manuales de bodega y despachos. Las
  reservas y liberaciones de otras órdenes también cambian lo disponible, pero orders-inventory no
  publica un evento por ellas, así que el carrito no se entera de ellas en vivo; el checkout las
  revalida igual.
