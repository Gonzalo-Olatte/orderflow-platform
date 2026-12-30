# ADR 0005 · Reanudación del canal en vivo desde el historial de cada instancia

- **Estado:** Aceptado; revisado el 22 de diciembre de 2026 por la 3.8.1 (ver
  [Revisión 3.8.1](#revisión-381-los-avisos-salen-después-de-guardar))
- **Fecha:** 17 de diciembre de 2026
- **Tarea:** 3.9 (reanudación, escalado a N instancias y avisos del carrito), sobre el
  [ADR 0004](0004-websocket-para-actualizaciones-en-vivo.md).

## Contexto

Con la 3.8, un navegador que pierde la conexión en vivo vuelve a leer por REST cada vista al
reconectar. La 3.9 pide que el cliente envíe `resume` con el último `event_id` recibido y reciba
lo que se perdió, sin duplicados, con varias instancias de audit-catalog detrás de un balanceador.

Hechos que condicionan la decisión:

1. **Cada instancia lee todos los eventos** de su propia cola en vivo, y RabbitMQ entrega a cada
   cola en el orden en que se publicaron en el exchange del que sale. Desde la 3.8.1 ese exchange
   es el de eventos registrados, y quien publica ahí es el consumidor de auditoría, de a un
   mensaje y después de guardarlo. Con un solo proceso consumidor (el despliegue actual), **todas
   las instancias ven la misma secuencia**: la del orden en que la auditoría guardó.
2. **`position` no es un cursor seguro.** Es el orden de inserción en el outbox, no el de
   confirmación: una transacción con una posición menor puede confirmarse, y publicarse, después
   que otra con una mayor. "Los eventos con `position` mayor que la del último recibido" puede
   saltarse uno.
3. **MongoDB iba atrasado respecto del canal en vivo** (hasta la 3.8.1): el evento se reenviaba
   al llegar a RabbitMQ, antes de que el consumidor lo guardara, y el último `event_id` de un
   cliente podía no estar todavía en la auditoría. Desde la 3.8.1 es al revés: todo lo que llega en
   vivo ya está guardado.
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
- Un evento de producto (stock o precio, 4.2.3) se entrega por dos canales (stock y el producto del carrito). El cliente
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
- **Avisos del carrito:** `stock_changed` reflejaba solo `StockAdjusted`. Desde la 4.2.1 también
  llegan las reservas y liberaciones de otras órdenes (ver
  [Revisión 4.2.1](#revisión-421-las-reservas-también-avisan)).

## Revisión 3.8.1: los avisos salen después de guardar

**Problema.** Hasta aquí, cada cola en vivo se enlazaba a `orders-inventory.#` en el exchange de
dominio `orderflow.events`, junto a la cola durable de auditoría. El relay de orders-inventory
publica con `mandatory` y da un evento por publicado si el broker lo enrutó a **alguna** cola. En
una instalación nueva, con la API arriba y el consumidor todavía sin arrancar (la cola durable no
existe), la cola en vivo bastaba para que el relay marcara el evento como publicado: la auditoría
no lo recibía nunca. El análisis del flujo completo del Sprint 3 lo reprodujo.

**Decisión.** El consumidor, después de guardar cada evento en MongoDB (nuevo o repetido), lo
anuncia en el exchange `fanout` durable `audit-catalog.events.recorded` y recién entonces confirma
(ack) el mensaje. Las colas en vivo se enlazan solo a ese exchange; la API no declara ni enlaza nada
en `orderflow.events`. Así, la respuesta del broker al relay ("¿llegó a alguna cola?") depende solo
de la cola de auditoría: sin ella, el evento vuelve al relay y queda pendiente en el outbox.

- Si anunciar falla, no hay ack: RabbitMQ reentrega, el evento se guarda como repetido y se anuncia
  otra vez. `LiveHub` ya descarta los `event_id` que repartió, así que el cliente no lo ve dos veces.
- Un repetido se anuncia siempre: el anuncio anterior pudo perderse si el proceso cayó entre
  guardar y anunciar.
- El nombre del exchange sale de la cola (`AUDIT_EVENTS_QUEUE` + `.recorded`): no hay variable
  nueva, y las pruebas y los recorridos de verificación, que usan colas propias, quedan aislados.

**Alternativas.** Que la API declarara la cola durable de auditoría antes de su cola en vivo tapaba
el caso de la instalación nueva, pero dejaba al relay sin distinguir "llegó a la auditoría" de "llegó a
cualquier cola de audit-catalog": cualquier cola de más en el exchange de dominio repetiría el
problema. Que el relay comprobara la cola por nombre acoplaba orders-inventory a la topología de
audit-catalog.

**Consecuencias.**

- Sin el consumidor arriba no hay avisos en vivo, y con MongoDB caído tampoco: los avisos dependen
  de que la auditoría guarde. Las conexiones siguen abiertas y la fuente de verdad sigue siendo
  REST.
- Lo que llega en vivo ya está en la línea de tiempo REST (hecho 3 invertido): un panel que recibe
  un evento y relee por REST lo encuentra.
- El orden en vivo es el orden en que se guardó. Un evento que esperó un reintento por MongoDB
  caído llega después de los que siguieron. Para que eso no haga retroceder al panel, un aviso de
  producto (precio y stock) nunca retrocede respecto del último que repartió esa instancia: la API
  descarta un aviso con una `position` menor o igual que la del último que repartió de esa clase
  (precio o stock) y SKU, y no lo guarda en el historial, así que `resume` tampoco lo reenvía.
  Límites: la instancia solo compara con lo que ella repartió. Si el aviso viejo llega antes que el
  nuevo, o a una instancia recién arrancada, se reparte y el panel queda atrasado hasta el aviso
  siguiente o hasta releer por REST (que no trae `position`, así que el panel no puede comparar esa
  lectura con un aviso). Desde la 4.2.3 el catálogo sí compara entre sí los precios que recibe en vivo. No se pierde información porque cada aviso trae valores completos (el precio vigente,
  el disponible), no diferencias. Por SKU la `position` sí
  sigue el orden real, a diferencia del hecho 2: orders-inventory escribe cada cambio de un
  producto con su fila bloqueada (lo fija `test_outbox_position.py`). Los eventos de una orden no
  se descartan: son su línea de tiempo, y el panel los ordena por `position`.
- Un paso más por evento (guardar y luego publicar), del orden de milisegundos.
- Si anunciar falla una y otra vez, el mensaje vuelve sin ack y cuenta para el límite de entregas
  de la cola: al pasarlo termina en `.dead` aunque ya esté guardado. Devolverlo desde ahí es
  inocuo (se guarda como repetido).
- Con más de un proceso consumidor, las instancias de la API podrían ver los anuncios en órdenes
  distintos y la reanudación entre instancias dejaría de ser exacta. Hoy hay uno; escalar el
  consumidor exige revisar este ADR.

## Revisión 4.2.1: las reservas también avisan

**Problema.** Crear, cancelar o vencer una orden cambia lo disponible sin tocar la bodega, y
orders-inventory no publicaba nada del producto. El catálogo quedaba desactualizado, y quien tenía
en su carrito la última unidad se enteraba recién al pagar.

**Decisión.** `Product` registra `StockReserved` y `StockReleased` al reservar y liberar, con el
stock resultante, en la misma transacción que la orden. Como todo cambio de reserva pasa por ese
agregado, ningún caso de uso puede olvidarlo. Se publican siempre; el panel decide cuáles muestra
en el carrito, porque solo él conoce la cantidad que tiene.

Cada evento de stock dice en `source_order_id` qué orden lo causó, también `StockAdjusted` al
despachar o recibir una devolución; en un ajuste manual es `null`. La auditoría lo guarda, así que
se sabe qué orden movió cada unidad aunque el job de vencimiento cancele varias en una pasada.
**No sale por `/ws`**: el canal `stock` y el del carrito los puede abrir cualquiera, y con el id de
una orden ajena se la puede leer o cancelar. Se revisará cuando haya inicio de sesión y permisos.

Los tres eventos de stock informan lo mismo, cuánto queda, así que `LiveHub` los trata como una
sola clase (`notice_kind`) al descartar avisos viejos y al compactar una reanudación. Con una clase
por tipo, un ajuste atrasado pisaría el disponible que dejó una reserva posterior.

**Alternativas.**

- **Reutilizar `StockAdjusted` con `change: 0`.** No exigía cambios en audit-catalog, pero mezclaba
  en la auditoría los movimientos de bodega con las compras: `change` es la diferencia de
  existencias, y un ajuste de cero unidades no dice qué pasó.
- **Que audit-catalog calculara el disponible desde `OrderCreated` y `OrderCancelled`.** Duplicaba
  la regla de stock fuera de orders-inventory.
- **Publicar solo al agotarse o cruzar un umbral.** Menos eventos, pero el catálogo muestra el
  disponible exacto y los necesita todos.

**Consecuencias.**

- El consumidor y la API de audit-catalog se despliegan antes que orders-inventory. Un consumidor
  anterior no conoce los tipos nuevos y los aparta en `.dead`; una API anterior los ignora, así que
  no los reparte en vivo ni los guarda para `resume`. El orden también es de seguridad: esa API sí
  conoce `StockAdjusted` y enviaría por `/ws` la orden de cada despacho y devolución. Por lo mismo,
  no se revierte solo la API de audit-catalog.
- Quien compra recibe también el aviso de su propia reserva. El panel relee el carrito antes de
  mostrar que no alcanza: como la compra y la reserva se guardan en la misma transacción, distingue
  su propia compra, también desde otra pestaña, que de todos modos no conoce su orden sin leerlo.
  Cuesta una lectura solo cuando el disponible no alcanza.
- Más eventos: uno por producto al reservar y otro al liberar. Una orden de un producto que vence
  sin pago pasa de 2 a 4. Los 10 000 eventos del historial cubren menos tiempo; pasado ese límite,
  el panel vuelve a leer por REST, como ya hacía. `LiveSettings.history` lo ajusta.
