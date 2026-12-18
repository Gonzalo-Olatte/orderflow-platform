# ADR 0005 · Reanudación del canal en vivo desde el historial de cada instancia

- **Estado:** Aceptado
- **Fecha:** 17 de diciembre de 2026
- **Tarea:** 3.9 (reanudación, escalado a N instancias y avisos del carrito), sobre el
  [ADR 0004](0004-websocket-para-actualizaciones-en-vivo.md).

## Contexto

Con la 3.8, un navegador que pierde la conexión en vivo vuelve a leer por REST cada vista al
reconectar. La 3.9 pide que el cliente envíe `resume` con el último `event_id` recibido y reciba
lo que se perdió, sin duplicados, con varias instancias de audit-catalog detrás de un balanceador.

Hechos que condicionan la decisión:

1. **Cada instancia lee todos los eventos** de su propia cola en vivo, y RabbitMQ entrega a cada
   cola en el orden en que el relay publicó. El relay publica de a una pasada (candado consultivo)
   y confirma cada lote antes del siguiente, así que **todas las instancias ven la misma
   secuencia**.
2. **`position` no es un cursor seguro.** Es el orden de inserción en el outbox, no el de
   confirmación: una transacción con una posición menor puede confirmarse, y publicarse, después
   que otra con una mayor. "Los eventos con `position` mayor que la del último recibido" puede
   saltarse uno.
3. **MongoDB va atrasado respecto del canal en vivo.** El evento se reenvía al llegar a RabbitMQ,
   antes de que el consumidor lo guarde; el último `event_id` de un cliente puede no estar todavía
   en la auditoría.
4. **La fuente de verdad es REST.** Si la reanudación no es posible, basta con decirlo: el panel
   vuelve a leer, como en la 3.8.

## Decisión

Cada instancia guarda en memoria los últimos **10 000** eventos que leyó, en el orden de su cola
(`RecentEvents`). El cursor del cliente es el `event_id`; la instancia lo ubica en su historial y
reenvía los posteriores que van a las suscripciones pedidas. Como la secuencia es la misma en todas
las instancias, el mismo `event_id` sirve en cualquiera de ellas.

- `resume` trae el `event_id` **y las suscripciones** a restaurar, y va antes de cualquier
  `subscribe`. Calcular lo perdido, activar las suscripciones y encolar `resumed` con los eventos
  ocurre sin ceder el bucle de eventos: nada llega entre medio, así que nada se pierde ni se repite
  (una prueba fuerza esa carrera y la versión que suscribe antes de consultar la orden falla).
- Si la instancia no puede saber qué se perdió el cliente, responde `resumed` con
  `complete: false`, deja las suscripciones activas y el panel vuelve a leer por REST: el
  `event_id` no está (muy antiguo, la instancia es más nueva), la instancia tiene RabbitMQ caído o
  lo perdió después de él (al cortarse y al reconectar vacía el historial, porque lo publicado
  durante el corte no le llegó), o lo que reenviar supera 50 mensajes ya compactados.
- **Se reenvía el estado, no la historia.** De cada SKU solo el último aviso de cada tipo (el
  último precio, el último disponible); de cada orden, todos sus eventos, porque son su línea de
  tiempo. Así el reenvío depende de cuántas cosas sigue el cliente y no de cuánto pasó: un precio
  que cambió 30 veces es un mensaje. Con más de 50 mensajes, releer por REST cuesta menos que
  decenas de avisos sueltos y deja la vista coherente de una vez.
- **Se restaura lo que se puede.** Una orden que no se puede validar (no existe todavía en la
  auditoría o MongoDB no responde) no impide restaurar el stock, el carrito ni las otras órdenes:
  `resumed` la lista en `failed` con su error y el panel la reintenta con `subscribe`. Con
  MongoDB caído, las órdenes siguientes no se consultan, para no sumar esperas de 2 s que atrasarían
  `resumed` y el `pong` que espera el panel.
- **El tiempo restante lo calcula el servidor.** Las cuentas regresivas (plazo de pago y
  vencimiento del carrito) parten de `seconds_left`, calculado al responder por REST, y el panel
  lo descuenta con un reloj monótono. La conexión en vivo no lo envía: el `OrderCreated` casi
  nunca llega en vivo (suscribirse exige que la auditoría ya lo tenga) y lo calcularía otro
  servidor con su propio reloj; una sola fuente evita que la cuenta salte. Corregir
  el reloj del navegador con la hora del servidor (la primera versión, con `server_time` en
  `pong`) dependía de la hora del equipo y había que recalcularlo al recargar; con
  `seconds_left`, recargar o volver a la pestaña es releer un número.
- Un `StockAdjusted` se entrega por dos canales (stock y el producto del carrito). El cliente
  informa en `resume` el canal por el que recibió su último `event_id`, y la instancia reenvía
  también las entregas de ese mismo evento que venían después: un corte entre las dos no pierde
  el aviso del carrito.

## Alternativas consideradas

| Opción | Por qué no |
|---|---|
| **Reanudar desde MongoDB por `position`** | Durable y compartida entre instancias, pero `position` no sigue el orden de confirmación (hecho 2) y la auditoría puede no tener todavía el último evento del cliente (hecho 3). Para no perder eventos habría que retener lo vivo mientras se consulta y deduplicar contra lo leído, y aun así un evento confirmado tarde con una posición menor quedaría fuera. |
| **RabbitMQ Streams** (cola de tipo stream con offset) | Da un historial compartido y durable, con lectura desde un offset. Pero el offset es del stream, no un `event_id`: habría que mapear uno al otro, sumar el plugin y el protocolo de streams a la operación, y retener los mensajes en disco. Para un aviso que tiene a REST de respaldo, es más infraestructura que beneficio. |
| **Redis u otro almacén compartido de eventos recientes** | Resolvería instancias recién arrancadas, a costa de un servicio más que operar, otro punto de falla y otra escritura por evento. Se puede adoptar más adelante sin cambiar el protocolo: `resume` y `resumed` no dicen de dónde sale el historial. |
| **Afinidad de sesión en el balanceador** | Obliga a volver a la misma instancia, que puede haber caído, y ata la escala al balanceador. Con un historial por instancia y la misma secuencia en todas, no hace falta. |

## Consecuencias

- **Positivas:** reanudación sin recargar por REST en el caso común (cortes breves de red,
  reinicio del navegador, otra instancia), sin dependencias nuevas, sin afinidad de sesión y sin
  duplicados. El protocolo dice explícitamente cuándo no pudo reanudar.
- **Memoria:** 10 000 eventos por instancia: del orden de decenas de MB con los payloads actuales
  (cada `AuditEvent` con su diccionario y sus cadenas ocupa unos pocos KB en CPython).
  `LiveSettings.history` lo ajusta.
- **Instancia recién arrancada:** no conoce eventos anteriores a su arranque; sus clientes reciben
  `complete: false` y vuelven a leer por REST.
- **Descartes de la cola en vivo:** si una instancia se atrasa más de 10 000 mensajes, RabbitMQ
  descarta los más antiguos de su cola y la instancia no lo detecta: su historial tendría un hueco
  y un `resume` sobre él respondería `complete: true` sin estarlo (la única excepción a esa
  garantía).
  Con el reparto actual (sin E/S por evento) no es esperable; si llegara a serlo, la cola puede
  enviar lo descartado a un dead-letter exchange y la instancia vaciar su historial al verlo.
- **Avisos del carrito:** `stock_changed` refleja solo `StockAdjusted`. Las reservas y
  liberaciones de otras órdenes no publican un evento en orders-inventory, así que no se avisan en
  vivo; el checkout las revalida.
