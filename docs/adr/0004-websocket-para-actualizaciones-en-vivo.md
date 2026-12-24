# ADR 0004 · WebSocket para las actualizaciones en vivo

- **Estado:** Aceptado
- **Fecha:** 17 de diciembre de 2026
- **Tarea:** 3.8 (protocolo base); la 3.9 agregó reanudación, escalado a N instancias y avisos del
  carrito ([ADR 0005](0005-reanudacion-del-canal-en-vivo.md)).

## Contexto

El panel muestra datos que cambian por acciones de otros: el stock del catálogo, el estado y la
línea de tiempo de una orden y, desde la 3.9, los precios y el stock de lo que hay en un carrito.
Hoy solo se ven recargando la página. audit-catalog ya consume todos los eventos de dominio desde
RabbitMQ, así que es el lugar natural para reenviarlos al navegador.

Lo que necesita el canal:

1. **Suscripciones que cambian durante la sesión.** Cada vista sigue lo que muestra: al abrir el
   detalle de una orden se suscribe a ella y al salir se desuscribe. Un carrito cambia sus SKU
   sin recargar (3.9).
2. **Confirmaciones y errores por pedido.** El panel tiene que saber si una suscripción quedó
   activa o por qué no (orden desconocida, auditoría caída), sin perder la conexión.
3. **Heartbeat en ambos sentidos.** El servidor cierra las conexiones muertas y el navegador
   detecta un servidor que dejó de responder para mostrar "Reconectando…" (spec de UI §6).
4. **Una sola conexión por pestaña**, aunque haya varias vistas suscritas a la vez.

## Decisión

Una conexión **WebSocket** con audit-catalog (`/ws`) y un protocolo propio de mensajes JSON
(`docs/live-protocol.md`): el cliente envía `subscribe`, `unsubscribe`, `ack` y `ping`; el servidor
responde `subscribed`, `unsubscribed`, `error` (con `code`) y `pong`, y empuja `event`.

Los comandos que cambian datos (crear, pagar, despachar o cancelar órdenes) **no** pasan por el
WebSocket: siguen por la API REST de orders-inventory con `Idempotency-Key`, que es donde viven la
idempotencia, las transacciones y los errores HTTP con su significado. El WebSocket solo avisa.

Cada instancia de la API lee los eventos de una cola propia, exclusiva y no durable, que desaparece
con la instancia. Desde la 3.8.1 esa cola no se enlaza al exchange de dominio sino al de eventos
registrados, donde el consumidor anuncia cada evento después de guardarlo: el relay de
orders-inventory da un evento por publicado si llega a alguna cola, y una cola en vivo en el exchange
de dominio lo hacía dar por publicado sin que la auditoría lo recibiera. Ver la revisión en el
[ADR 0005](0005-reanudacion-del-canal-en-vivo.md#revisión-381-los-avisos-salen-después-de-guardar).

## Alternativas consideradas

| Opción | Por qué no |
|---|---|
| **Server-Sent Events (SSE)** | Es unidireccional: el servidor habla y el navegador solo escucha. Cambiar las suscripciones obligaría a cerrar y reabrir el stream con otros parámetros en la URL, o a llevarlas por peticiones REST aparte que el servidor tendría que asociar a cada stream (estado compartido y una carrera entre la petición y el stream). Las confirmaciones y errores por suscripción tampoco tienen un canal de vuelta, y el heartbeat del cliente hacia el servidor no existe. A su favor: reconexión automática y `Last-Event-ID` incluidos, y pasa por cualquier proxy HTTP. |
| **Polling REST periódico** | Simple y sin estado, pero cada vista consulta aunque nada cambie, la latencia es la del intervalo y la carga crece con los usuarios conectados. Se mantiene como respaldo: sin conexión en vivo el panel sigue funcionando por REST (spec §6). |
| **WebSocket con un broker STOMP o socket.io** | Aportan salas y reconexión, pero suman una dependencia y un protocolo que el resto del sistema no usa. Lo que necesitamos (dos clases de canal, cuatro mensajes por lado) cabe en un protocolo JSON chico, validado con los mismos modelos pydantic de la API. |

## Consecuencias

- **Positivas:** suscripciones dinámicas, respuestas por pedido (con un `id` opcional que la
  respuesta repite) y heartbeat sobre una sola conexión. El protocolo es explícito y validado: un
  mensaje inválido recibe un `error` y la conexión sigue abierta.
- **Estado por conexión:** cada instancia guarda en memoria quién está suscrito a qué. Como cada
  una lee su propia cola, todas reciben todos los eventos (probado con tres instancias en procesos
  separados en la 3.9); la reanudación con `resume` está en el
  [ADR 0005](0005-reanudacion-del-canal-en-vivo.md).
- **Sin entrega garantizada:** un evento publicado mientras la instancia está desconectada de
  RabbitMQ no llega por el WebSocket. Desde la 3.9, el navegador que se reconecta recupera lo que
  se perdió con `resume`; si la instancia no puede saberlo, se lo dice y el panel vuelve a leer por
  REST, que sigue siendo la fuente de verdad (spec §6).
- **Seguridad pendiente:** `/ws` no autentica, igual que el resto de la API hasta la 4.11. Además,
  los navegadores no aplican CORS al WebSocket: una página de otro sitio puede abrir `/ws` desde el
  navegador de un usuario y leer el stock y los eventos de una orden cuyo id conozca, algo que por
  REST el navegador le impide leer. Mientras el servicio no se publique, el riesgo es bajo; antes de
  exponerlo, el handshake debe validar el `Origin` contra una lista de orígenes permitidos y, con la
  4.11, el token del usuario.
- **Operación:** los proxys y balanceadores delante de audit-catalog deben permitir el `Upgrade` y
  un tiempo de inactividad mayor que el del servidor (90 s).
