# Protocolo de la conexión en vivo (`/ws`)

audit-catalog expone `ws://<host>:8001/ws`. El panel abre una sola conexión por pestaña y, por
ella, cada vista se suscribe a lo que muestra. La decisión de usar WebSocket está en el
[ADR 0004](adr/0004-websocket-para-actualizaciones-en-vivo.md); la de reanudar desde el historial de
cada instancia, en el [ADR 0005](adr/0005-reanudacion-del-canal-en-vivo.md).

El WebSocket **solo avisa**: los comandos que cambian datos (crear, pagar, despachar o cancelar
órdenes, aceptar un precio, comprar el carrito) siguen por la API REST de orders-inventory con
`Idempotency-Key`. El checkout sigue siendo la garantía (revalida precio y stock): los avisos del
carrito evitan que el cliente se entere recién al pagar.

## Orígenes permitidos

El navegador informa en la cabecera `Origin` qué página abre la conexión. Si no está en
`ALLOWED_ORIGINS` (la misma lista que usan las dos APIs), el servidor responde **403** al handshake y
nunca acepta la conexión: ningún mensaje llega a enviarse. La comparación es exacta, con esquema, host
y puerto. Con la lista vacía no entra ninguna página.

Una conexión **sin** `Origin` se acepta: los navegadores siempre la envían, así que quien no la trae es
un script o un servicio. Un cliente así también podría inventarla: esto protege a los usuarios de
páginas ajenas y no reemplaza la autenticación, pendiente en la
[tarea de acceso](https://app.clickup.com/t/1dffe4jf9pr).

El navegador no le dice al panel por qué falló el handshake: ve un cierre `1006` y sigue reintentando.
El motivo está en el log `live.connection.rejected`, con el origen recibido.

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
| `order` | `order_id` (UUID; se acepta en mayúsculas o sin guiones y se normaliza) | `event` con `OrderCreated`, `OrderPaid`, `OrderCancelled`, `OrderDispatched`, `OrderDelivered`, `OrderDeliveryFailed`, `OrderRetracted`, `OrderReturned` y `RefundRequested` de esa orden |
| `stock` | — | `event` con los eventos de todos los productos, lo que muestra el catálogo: `StockAdjusted` (cambió la bodega), `StockReserved` y `StockReleased` (una orden apartó o liberó unidades) y `ProductPriceChanged` (cambió el precio) |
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
  Ante `store_unavailable` reintenta sin rendirse, con esperas de 1 a 30 s.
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
{"type": "event", "channel": "stock", "order_id": null, "event": {
  "event_id": "9e1d…", "event_type": "ProductPriceChanged", "event_version": 1,
  "aggregate_id": "TSH-001", "position": 813, "occurred_at": "2026-12-17T18:43:10.002110Z",
  "correlation_id": "f31b…", "payload": {"sku": "TSH-001", "old_price": "10000", "old_currency": "CLP",
  "new_price": "12000", "new_currency": "CLP"}}}
{"type": "price_changed", "sku": "TSH-001", "event_id": "9e1d…", "position": 813,
 "occurred_at": "2026-12-17T18:43:10.002110Z", "old_price": "10000", "old_currency": "CLP",
 "new_price": "12000", "new_currency": "CLP"}
{"type": "stock_changed", "sku": "MUG-002", "event_id": "b7c2…", "position": 814,
 "occurred_at": "2026-12-17T18:43:15.540012Z", "available": 1}
{"type": "resumed", "complete": true, "replayed": 2, "id": "volver",
 "subscriptions": [{"channel": "cart", "order_id": null, "skus": ["MUG-002", "TSH-001"]}],
 "failed": [{"channel": "order", "order_id": "5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10",
             "code": "store_unavailable", "detail": "La auditoría no está disponible; reintentar"}]}
```

- `event` trae los mismos campos que la línea de tiempo REST salvo `recorded_at`. Se envía
  después de que la auditoría lo guardó: lo que llega en vivo ya está en la línea de tiempo REST.
  `aggregate_id` es la orden o, en los eventos de producto (stock y precio), el SKU. A los eventos
  de stock se les quita `source_order_id`, la orden que movió el stock: queda en la auditoría.
- `price_changed` sale de `ProductPriceChanged` y `stock_changed` de cualquiera de los tres eventos
  de stock. Los tres traen `on_hand`, `reserved` y `available` ya actualizados; solo cambia el dato
  del movimiento: `change` en `StockAdjusted` y `quantity` en los otros dos. `available` es lo
  disponible para nuevas órdenes; el panel compara con la cantidad del carrito (la conoce él, no el
  servidor) y avisa si ya no alcanza (spec de UI §5.2). Un cliente suscrito al stock y a un carrito
  con ese SKU recibe el cambio dos veces: como `event` del canal `stock` y como `stock_changed` o
  `price_changed` del carrito.
- En el canal `stock`, `ProductPriceChanged` trae en `payload` el precio y la moneda anteriores y los
  nuevos, como texto decimal, igual que la API REST.
- Cada `event`, `price_changed` y `stock_changed` trae su `event_id`: el cliente guarda el último
  que recibió, de cualquier canal, y por cuál llegó (`order` o `stock` según el `channel` del
  `event`; `cart` en los avisos del carrito), para reanudar.
- Un mismo evento puede llegar también por REST: las vistas de una orden usan el aviso solo para volver a
  leer por REST, así que no lo muestran dos veces.
- `pong` trae `server_time`, la hora del servidor. Sirve para diagnóstico; las cuentas regresivas
  no dependen de ella (usan `seconds_left` de la API REST).

### Códigos de error

Ningún error cierra la conexión. El `detail` nombra el campo con problemas, pero nunca repite el
valor recibido.

| `code` | Cuándo |
|---|---|
| `invalid_message` | No es JSON, no es un objeto, `type` desconocido, falta un campo, sobra uno o tiene otro tipo, un SKU no es válido, `resume` repite una suscripción, o el frame es binario. |
| `message_too_large` | El mensaje supera 12 288 bytes. |
| `order_not_found` | La auditoría no tiene eventos de esa orden: no existe o todavía no llegan. En `resume` no es un `error`: la orden va en `failed` de `resumed` y lo demás se restaura. |
| `store_unavailable` | MongoDB no respondió (tope de 2 s) al validar una orden. Reintentar; las suscripciones al stock y al carrito y el `ping` siguen funcionando (los avisos llegan mientras el consumidor pueda guardar). En `resume`, igual que `order_not_found`: va en `failed`. |
| `too_many_subscriptions` | La conexión ya tiene 50 suscripciones, o un `resume` pide más. |
| `resume_not_allowed` | `resume` llegó cuando la conexión ya tenía suscripciones: va primero, en una conexión nueva. |

## Reanudación

Al reconectar (spec de UI §6), el panel abre una conexión nueva y envía **un** `resume` con el
último `event_id` que recibió, el canal por el que le llegó y todas las suscripciones que tenía,
antes de cualquier otro `subscribe`. Cualquier instancia de audit-catalog sirve. Si nunca recibió un
evento (no tiene `event_id`), no reanuda: se suscribe con `subscribe` y lee por REST.

El canal importa en un caso: un evento de producto se entrega primero por `stock` y después, como
`stock_changed` o `price_changed`, por el carrito. Si la conexión se cortó entre las dos entregas,
el cliente tiene ese `event_id` pero le falta el aviso del carrito; con `"channel": "stock"` el
servidor lo reenvía también. Sin `channel`, reenvía solo lo posterior a `event_id`.

1. El servidor valida el mensaje. Si es inválido, pide más de 50 suscripciones o la conexión ya
   tenía suscripciones, responde `error` y no suscribe nada.
2. Valida cada orden (como en `subscribe`). Las que fallan no se restauran y van en `failed` de
   `resumed`, cada una con su `code` (`order_not_found` o `store_unavailable`) y su `detail`. Lo
   demás (otras órdenes, stock, carrito) se restaura igual. Si MongoDB no responde en una orden,
   las siguientes se dan por fallidas sin volver a consultarlo: cada consulta espera hasta 2 s, y
   en serie atrasarían `resumed` y el `pong` que espera el panel, que lo haría reconectar. El
   panel reintenta cada orden fallida con `subscribe` (si se restauró otra suscripción, la conexión
   ya no acepta `resume`; si fallaron todas, puede volver a enviar `resume`) y lee su línea de
   tiempo por REST: de esas órdenes no se reenvía nada.
3. Sin ceder el control entre medio, busca en los eventos recientes que leyó la instancia los
   posteriores a `event_id` que van a las suscripciones restauradas, activa esas suscripciones y
   encola `resumed` seguido del **estado de lo que cambió**, en el orden en que se publicó:
   - de cada SKU (canal `stock` o carrito), solo el último aviso de cada tipo: el último
     `stock_changed` (o `event` de stock en `stock`, sea ajuste, reserva o liberación) y el último
     `price_changed` (o `event` con `ProductPriceChanged` en `stock`). Lo intermedio ya no importa:
     el disponible y el precio vigentes son los del último. El `old_price` de un cambio de precio reenviado es el del último cambio, no el que vio
     el cliente: el panel compara el precio nuevo con el que tiene su carrito;
   - de cada orden, todos sus eventos: son su línea de tiempo (una orden tiene a lo sumo unos 8).

   Si el último aviso de un SKU no se puede armar (al evento le falta un dato), se reenvía el
   anterior que sí: es lo mismo que habría recibido conectado, porque en vivo ese aviso tampoco se
   envía. Lo que llega después va detrás. Así nada se pierde, y el último mensaje que recibe el
   cliente es su nuevo cursor.

   El canal `stock` es estado, no historial: el `event` reenviado trae el `available`, el
   `reserved` y el `on_hand` vigentes, pero su `change` o `quantity` es solo el del último
   movimiento. Los movimientos intermedios se leen por REST.
4. `resumed` dice si la reanudación fue completa:
   - `complete: true`: `replayed` mensajes siguen a `resumed` y el panel no necesita volver a leer
     nada por REST (salvo las órdenes de `failed`).
   - `complete: false`: la instancia no puede ponerlo al día. Las suscripciones restauradas quedan
     activas igual, sin reenviar nada, y el panel vuelve a leer por REST el dato de cada vista
     (como en la 3.8, pero ya suscrito, así que no se pierde lo que llegue mientras lee).

`complete` es `false` cuando la instancia:

- no conserva ese `event_id`: guarda los últimos **10 000** eventos que leyó; uno anterior, uno que
  nunca leyó (la instancia arrancó después) o un `event_id` inventado no sirven;
- perdió su conexión con RabbitMQ después de ese evento, o la tiene caída ahora: lo publicado
  durante el corte no le llega, así que mientras dura no reanuda y al reconectar olvida todo lo
  anterior. Entre el corte y el momento en que la instancia lo detecta (al instante si se cierra
  el socket; hasta el heartbeat de AMQP si la red queda colgada) aún responde `complete: true`;
- tendría que reenviar más de **50** mensajes ya compactados. Con un carrito, el stock y unas
  pocas órdenes, 50 cubre un corte de minutos con actividad normal (cada SKU cuenta a lo sumo cuatro
  veces, por cambiado que esté: en `stock`, un `event` de stock y uno de precio; en el carrito,
  `stock_changed` y `price_changed`). Pasado eso, el cliente tiene muchas cosas desactualizadas a la
  vez, y leerlas por REST (el carrito, el catálogo y las órdenes, una petición cada uno) cuesta
  menos y deja la vista coherente de una vez, en lugar de decenas de avisos sueltos. También
  queda lejos del tope de 500 mensajes pendientes, para que el reenvío nunca cierre la conexión
  con 4429.

Por qué funciona en cualquier instancia y no se usa `position`: está en el
[ADR 0005](adr/0005-reanudacion-del-canal-en-vivo.md).

## Cuentas regresivas

Las dibuja el navegador, pero **cuánto falta lo dice el servidor**: el reloj del equipo del
cliente no interviene. El servidor no envía un mensaje por segundo, y la conexión en vivo no
envía el tiempo: su única fuente es la API REST de orders-inventory.

- **`seconds_left`:** segundos enteros que faltan, calculados por el servidor en el momento de
  responder, nunca negativos. Lo traen:
  - toda respuesta de orders-inventory con una orden (`POST /orders`, `GET /orders/{id}`, pago,
    cancelación…): lo que falta para pagar; `null` si la orden ya no está en `PENDING_PAYMENT`;
  - toda respuesta con un carrito (`GET /carts/{id}` y las que lo modifican): lo que falta para
    que venza por inactividad (2 h desde el último cambio); `null` si ya se compró.

  El reintento con la misma `Idempotency-Key` responde la misma orden con su estado actual (y
  `Idempotent-Replayed: true`), así que su `seconds_left` también es el de ahora.

  Por qué no viaja por `/ws`: para suscribirse a una orden la auditoría ya debe tener su
  `OrderCreated`, así que ese evento casi nunca llegaría en vivo, y lo calcularía otro servidor con
  su propio reloj. Una sola fuente evita que la cuenta salte entre dos valores.
- **Eventos de la orden:** `OrderPaid` u `OrderCancelled` por la conexión en vivo detienen la
  cuenta: la orden ya no está pendiente.
- **Cómo cuenta el panel:** al recibir `seconds_left` guarda `performance.now()` y muestra
  `seconds_left - (performance.now() - entonces) / 1000`. `performance.now()` es un reloj
  monótono: no salta si el usuario o el sistema cambian la hora del equipo.
- **Recarga y cambio de pestaña:** al recargar la página no queda nada en memoria; el panel vuelve
  a leer la orden o el carrito por REST y retoma la cuenta desde un `seconds_left` fresco. Al
  volver a una pestaña que estuvo en segundo plano (evento `visibilitychange`), hace lo mismo: el
  navegador frena los temporizadores de las pestañas ocultas, y releer evita arrastrar ese
  desfase. Al reconectar la conexión en vivo, igual.
- **El vencimiento lo decide el servidor:** cuando el plazo de pago se cumple, el job de
  vencimiento (2.11) cancela la orden y llega `OrderCancelled` con `reason: "PAYMENT_EXPIRED"` por
  el canal de la orden: el panel deja de contar y muestra el estado nuevo. Si su cuenta llega a 0
  antes, muestra "Venciendo…" y espera ese evento o relee la orden; nunca da la orden por cancelada
  por su cuenta. Los avisos del carrito no lo modifican, así que no cambian su plazo.

## Heartbeat y cierres

- El cliente envía `ping` cada 15 s. Cualquier mensaje cuenta como señal de vida.
- Si el servidor no recibe nada en **90 s**, cierra con el código **4408**. El margen es por las
  pestañas ocultas: a los 5 minutos, los navegadores basados en Chromium espacian sus temporizadores
  y el `ping` sale cada 61 s. Con un tope menor, cada pestaña oculta se cortaría y reconectaría sin
  parar.
- Si un cliente acumula **500** mensajes sin poder enviarse (eventos o respuestas: no los está
  leyendo), el servidor lo cierra con **4429** sin esperar a vaciar la cola, en vez de retener
  memoria sin límite. Si tampoco acepta el frame de cierre en 5 s, corta la conexión.
- Del lado del cliente, si no llega ningún mensaje en los 10 s que siguen a un `ping`, el panel da la
  conexión por caída: pasa el indicador a "Reconectando…" (spec de UI §6). Tras cualquier cierre,
  reconecta y envía `resume`.

## Escalado

El consumidor de auditoría, después de guardar cada evento en MongoDB, lo anuncia en el exchange
`fanout` `audit-catalog.events.recorded`. Cada instancia de la API lee de su propia cola
`audit-catalog.live.<id>` (exclusiva, no durable) enlazada a ese exchange. Con N instancias, cada
evento llega a las N colas en vivo. La API nunca se engancha al exchange de dominio
`orderflow.events`: ahí la única cola de audit-catalog es la durable `audit-catalog.events`, así que
el relay de orders-inventory solo da un evento por publicado si llegó a la auditoría (ADR 0005).
Sin el consumidor arriba no hay avisos en vivo. Un balanceador puede mandar a cada cliente a cualquier
instancia, sin afinidad: la reanudación funciona en otra instancia distinta de la anterior.

## Garantías y límites

- Un cliente conectado recibe los eventos de sus suscripciones en el orden en que la auditoría los
  guardó (casi siempre el de publicación; un evento que esperó un reintento por MongoDB caído
  llega después de los siguientes), sin duplicados dentro de cada canal. Un aviso de producto
  (`price_changed`, `stock_changed` y los `event` del canal `stock`) nunca retrocede respecto del
  último que envió la instancia: uno con una `position` menor o igual que la del último enviado de
  ese SKU y esa clase (precio o stock) se descarta: un ajuste viejo no pisa una reserva posterior.
  Si el viejo llega primero, o a una instancia recién arrancada, se envía y el siguiente aviso (o
  releer por REST) lo corrige. El catálogo además recuerda la `position` del último precio de cada
  producto y descarta uno anterior, aunque se haya reconectado a otra instancia: un precio cambia
  rara vez, así que el siguiente aviso podría tardar días en corregirlo. Los eventos de una orden
  llegan todos, y el orden lo da audit-catalog al releer la línea de tiempo. Al reanudar recibe el estado de lo que cambió (el último
  aviso de cada tipo por SKU y todos los eventos de cada orden), no cada aviso intermedio.
- Una reentrega o un nuevo anuncio de un evento que la instancia ya repartió no se entrega de
  nuevo, mientras siga en su historial (los últimos 10 000; se vacía con cada corte de RabbitMQ).
- Si la instancia se atrasa, los eventos esperan en su cola de RabbitMQ (como máximo 10 000; se
  descartan los más antiguos), no en la memoria del proceso. Si se llegara a descartar alguno, la
  instancia no lo sabe: ni las conexiones abiertas ni un `resume` (que respondería `complete: true`
  con un hueco) se enteran. La fuente de verdad sigue siendo REST.
- Las conexiones que siguen abiertas durante un corte de RabbitMQ no reciben lo publicado en ese
  intervalo, y el servidor no se lo avisa (igual que en la 3.8): solo un `resume` posterior
  responde `complete: false`. Avisarles está pendiente de decidir.
- Si RabbitMQ se cae, la conexión sigue abierta (responde `ping` y acepta suscripciones) y la
  instancia vuelve a conectarse sola con una espera creciente de 1 a 30 s.
- `stock_changed` llega con cada cambio de stock del SKU, también cuando la orden de otra persona
  reserva o libera unidades (4.2.1). Es un aviso, no una reserva: entre el aviso y la compra
  alguien puede llevarse la unidad, y por eso el checkout revalida el stock con bloqueo.
- El aviso no dice qué orden movió el stock: con el id de una orden ajena, cualquiera podría leerla o
  cancelarla por REST. Quien compra recibe también el aviso de su propia reserva; por eso, si
  `available` no alcanza, el panel relee el carrito (`GET /carts/{id}`) antes de avisar: la compra y
  la reserva se guardan en la misma transacción, así que un carrito ya comprado se ve como tal, con
  su `order_id` (spec de UI §5.2).
- El servidor no filtra: envía cada cambio, y el panel decide cuáles mostrar. En el carrito, solo
  cuando `available` queda por debajo de la cantidad que tiene (spec de UI §5.2). Un despacho no
  cambia `available` (esas unidades ya estaban reservadas), pero también llega.
