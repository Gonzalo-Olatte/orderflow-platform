# audit-catalog

Servicio de lectura y trazabilidad de OrderFlow. Consume los eventos de dominio desde RabbitMQ de forma
idempotente (índice único por `event_id`), construye la línea de tiempo de auditoría de cada orden y
administra atributos dinámicos de productos sin esquema rígido. Guarda también la marca con que el
panel se muestra a cada tenant.

**Stack:** FastAPI · MongoDB · RabbitMQ

## Capas (Arquitectura Hexagonal + DDD)

El código vive en `src/audit_catalog/` (src layout estándar de Python) y se importa como
`audit_catalog.<capa>`. La estructura y las herramientas son las mismas de orders-inventory.

| Capa              | Responsabilidad                                                              |
|-------------------|------------------------------------------------------------------------------|
| `domain/`         | Entidades, value objects y errores de negocio. Python puro, sin logs.        |
| `application/`    | Casos de uso que dependen solo de puertos; identificador de correlación.     |
| `infrastructure/` | Adaptadores: API FastAPI y `/ws`, logs JSON, MongoDB y el consumidor RabbitMQ. |

`scripts/` guarda herramientas de verificación manual (ver
[Catálogo con atributos dinámicos](#catálogo-con-atributos-dinámicos)); no forman parte del servicio.

Dos pruebas de arquitectura (`tests/unit/architecture/`) hacen cumplir los límites:

- **`test_domain_purity.py`:** el dominio solo importa la librería estándar y a sí mismo, sin
  `logging` ni imports relativos.
- **`test_infrastructure_boundary.py`:** ni `domain` ni `application` importan el driver de
  MongoDB (`pymongo`, `motor`, `bson`), los clientes de RabbitMQ (`aio_pika`, `aiormq`, `pamqp`,
  `pika`) ni el framework web (`fastapi`, `starlette`, `pydantic`, `uvicorn`, `websockets`).

## API y observabilidad

```bash
make audit-api   # desde la raíz: http://localhost:8001/docs
```

Sin `make`, desde esta carpeta:
`uv run --env-file ../../.env uvicorn audit_catalog.infrastructure.api.app:create_app --factory --port 8001 --ws-max-size 16384`.

- `GET /health` comprueba MongoDB y RabbitMQ, cada uno con un tope de 2 segundos:
  `{"status": "ok", "dependencies": {"mongodb": "up", "rabbitmq": "up"}}`. Si falta alguno,
  `status` es `degraded` y el código sigue siendo 200: el servicio está arriba y reiniciarlo no
  repararía la dependencia. Informa si el broker responde, no si el consumidor está corriendo, que
  es otro proceso.
- Arrancar no abre conexiones, así que la API levanta aunque MongoDB y RabbitMQ estén caídos. Las
  variables de conexión sí son obligatorias: si falta una, el arranque se detiene y la nombra.
- Los logs salen en JSON, un objeto por línea y siempre en UTF-8 (también en Windows con la salida
  redirigida), con el mismo formato que orders-inventory: `timestamp`, `level`, `logger`,
  `message` y `request_id`. El nivel se lee de `LOG_LEVEL`.
- **Orígenes permitidos.** Un navegador solo puede usar la API y abrir `/ws` desde las páginas de
  `ALLOWED_ORIGINS`, una lista separada por comas (`http://localhost:4200` en `.env.example`). Vacía,
  desde ninguna otra página. Un valor que no es un origen (`*`, con ruta o barra final) detiene el
  arranque. Una ruta nueva que use otro método o cabecera debe sumarlo en
  `infrastructure/api/origins.py`; una prueba lo exige.
- Cada petición registra `http.request.started` y `http.request.completed` y devuelve
  `X-Request-ID` (se acepta el del cliente si es seguro). El permiso que pide el navegador antes de
  enviar JSON (`OPTIONS`) lo responde CORS: no se registra ni lleva esa cabecera.

## Consumidor de eventos

```bash
make consume   # desde la raíz; sin make, desde esta carpeta:
uv run --env-file ../../.env audit-catalog-consumer
```

Es un proceso aparte de la API. Lee la cola durable `audit-catalog.events`, enlazada a
`orders-inventory.#` en el exchange `orderflow.events`, y guarda cada evento en la colección
`events` de MongoDB. Después de guardarlo lo anuncia en `audit-catalog.events.recorded`, de donde
lo toma la conexión en vivo. Recibe todos los tipos que publica orders-inventory y no solo algunos: el relay
publica con `mandatory` y se detiene en el primer evento que no llega a ninguna cola.

| Situación | Qué hace |
|-----------|----------|
| Evento nuevo | Lo inserta, confirmado en el journal de MongoDB, lo anuncia a la conexión en vivo y recién entonces hace el ack. |
| `event_id` repetido | El índice único rechaza la inserción; se registra como duplicado, se anuncia de nuevo (la API descarta lo que ya repartió) y se hace el ack. |
| RabbitMQ falla al anunciar | No hay ack: el mensaje vuelve, se guarda como repetido y se anuncia al reintentar. |
| Cuerpo malformado, tipo desconocido o documento que MongoDB no admite | Pasa directo a `audit-catalog.events.dead`, sin reintentos, con un log `ERROR`. No bloquea a los siguientes ni se pierde. |
| Mensaje que el cliente AMQP no puede leer, o que tumba el proceso | RabbitMQ cuenta cada entrega sin ack y a la undécima lo mueve a `.dead`. Mientras tanto los siguientes esperan unos segundos. |
| MongoDB cae en marcha | Reintenta cada mensaje con espera creciente; si agota los reintentos, pasa a `.dead` con la causa. |
| MongoDB caído al arrancar | No consume nada: los mensajes esperan en la cola, sin gastar reintentos. |
| RabbitMQ caído, o la cola fue borrada | Reconecta y vuelve a declarar la cola. |

Las reconexiones esperan 1 segundo, luego 2, 4 y así hasta 30, al arrancar y en marcha; al lograr
conectar, la espera vuelve a 1. La cola se declara antes de tocar MongoDB, así que los eventos se
acumulan en ella aunque la base esté caída. Si se corta la conexión entre guardar y hacer el ack,
RabbitMQ vuelve a entregar el mensaje y el índice único evita el segundo registro.

Cada documento guarda el sobre del evento (`event_id`, `event_type`, `event_version`,
`aggregate_id`, `occurred_at`, `position`, `payload`), su `correlation_id`, `recorded_at` y
`order_id`, que es `null` en los eventos de producto (`StockAdjusted`, `StockReserved`,
`StockReleased` y `ProductPriceChanged`). En los de stock, `payload.source_order_id` es la orden que
movió las unidades, o `null` si fue un ajuste manual; la conexión en vivo no lo envía.
MongoDB guarda los instantes con precisión de milisegundos. Al arrancar, el consumidor crea los
índices `uq_events_event_id` (único) y `ix_events_order_id_position`.

Todos los logs de un mensaje llevan `event_id`, `correlation_id` (el mismo identificador que registró
orders-inventory al publicar) y `retries`, los reintentos que ya lleva: `events.event.recorded`,
`events.event.duplicate`, `events.message.retry_scheduled` (`WARNING`, con `retry_in_seconds`),
`events.message.retries_exhausted` y `events.message.rejected` (`ERROR`).

### Reintentos y dead-letter

```mermaid
flowchart LR
    P[orders-inventory] --> Q[audit-catalog.events]
    Q --> C{Consumidor}
    C -- registrado o repetido --> M[(MongoDB)]
    M -- después de guardar --> L["audit-catalog.events.recorded (en vivo)"]
    C -- MongoDB no responde --> R["audit-catalog.events.retry.&lt;ms&gt;"]
    R -- vence la espera --> Q
    C -- reintentos agotados --> D[audit-catalog.events.dead]
    C -- malformado o desconocido --> D
```

| Variable | Por defecto | Qué define |
|----------|-------------|------------|
| `AUDIT_MAX_RETRIES` | 30 | Reintentos después del primer intento (0 a 50; con 0 va directo a `.dead`). |
| `AUDIT_RETRY_FIRST_DELAY_SECONDS` | 1 | Espera antes del primer reintento; se duplica en cada uno. |
| `AUDIT_RETRY_MAX_DELAY_SECONDS` | 60 | Espera máxima. |

- **Cuánto cubre:** con esos valores, al menos 25 minutos de caída de MongoDB. Es más cuando hay
  muchos eventos en espera, porque se procesan de a uno y cada intento fallido tarda unos 5 segundos
  más. Si dura más, los eventos quedan en `.dead`, desde donde se pueden devolver (ver más abajo). Cuando MongoDB vuelve, un
  evento en espera puede tardar hasta un minuto en registrarse.
- **Sin pérdida ni duplicados:** primero se publica la copia en la cola de reintento, con
  confirmación del broker, y después se hace el ack del original. Un corte entre los dos pasos
  entrega el evento dos veces, y el índice único por `event_id` descarta el segundo.
- **Orden:** un evento que espera su reintento no detiene a los siguientes, así que pueden quedar
  registrados antes que él. Por eso la línea de tiempo no se ordena por `recorded_at` sino por
  `position` (ver [Línea de tiempo de auditoría](#línea-de-tiempo-de-auditoría)).
- **Causa en `.dead`:** headers `x-audit-dead-reason` (`retries_exhausted` o `unprocessable`),
  `x-audit-dead-error-type`, `x-audit-dead-error` y `x-audit-dead-retries`.
- **Cambiar las esperas** no choca con las colas existentes, porque la espera va en el nombre. Las
  colas de reintento que dejan de usarse se vacían solas al vencer y luego se pueden borrar.
- **La cola `audit-catalog.events` pasó de clásica a quorum** para contar las entregas fallidas
  (`x-delivery-limit`). RabbitMQ no cambia el tipo de una cola que existe: con la anterior, el
  consumidor registra `events.consumer.unavailable` con `PRECONDITION_FAILED` hasta borrarla.
  Si no quedan eventos pendientes, con el consumidor detenido basta
  `docker compose exec rabbitmq rabbitmqctl delete_queue audit-catalog.events --if-empty --if-unused`.
  Para recrearla sin perder eventos: detener el relay de orders-inventory, que conserva los nuevos en
  su outbox; dejar corriendo el consumidor anterior hasta que `audit-catalog.events` y las
  `.retry.<ms>` queden vacías; detenerlo, borrar la cola, arrancar el consumidor nuevo y después el
  relay.
- **`.dead` mezcla tres casos:** los que se pueden recuperar (`retries_exhausted`), los que no
  (`unprocessable`) y los que el cliente AMQP no pudo leer. Al devolverlos se mueven todos; los que no
  se pueden procesar regresan a `.dead` una sola vez, con otro log `ERROR`.
- **Un mensaje ilegible no lleva los headers `x-audit-*`**, porque lo aparta RabbitMQ y no el
  consumidor: tiene `x-first-death-reason` = `delivery_limit`. En el log solo se ven varios
  `events.consumer.unavailable` seguidos, uno por entrega.

### Cómo verificar

En PowerShell, desde la raíz del repositorio, con las credenciales de `.env.example`. No debe haber
otro consumidor corriendo.

**Terminal 1**, el consumidor con 3 reintentos (espera 2, 4 y 8 segundos):

```powershell
docker compose up -d --wait
cd backend/audit-catalog
$env:AUDIT_MAX_RETRIES = "3"
$env:AUDIT_RETRY_FIRST_DELAY_SECONDS = "2"
uv run --env-file ../../.env audit-catalog-consumer
```

**Terminal 2**, funciones para publicar un evento, contar los mensajes de una cola y buscar un evento
en MongoDB:

```powershell
$api = "http://localhost:15672/api"
$auth = @{ Authorization = "Basic " + [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("orderflow:orderflow")) }
function Publish-Body($id, $body) {
    $message = @{ routing_key = "orders-inventory.OrderCreated"; payload = $body; payload_encoding = "string"
        properties = @{ message_id = $id; type = "OrderCreated"; correlation_id = "prueba-manual"; delivery_mode = 2 } }
    (Invoke-RestMethod "$api/exchanges/%2F/orderflow.events/publish" -Method Post -Headers $auth -Body ($message | ConvertTo-Json -Depth 5)).routed
}
function Publish-Event {
    $id = [guid]::NewGuid().ToString()
    $event_body = @{ event_id = $id; event_type = "OrderCreated"; event_version = 1; aggregate_id = "order-manual"
        occurred_at = [DateTime]::UtcNow.ToString("o"); payload = @{ order_id = "order-manual" } } | ConvertTo-Json
    if (-not (Publish-Body $id $event_body)) { throw "El evento no llego a ninguna cola" }
    $id
}
function Get-Count($queue) { docker compose exec rabbitmq rabbitmqctl -q list_queues name messages | Select-String "^$queue\s" }
function Find-Event($id) { docker compose exec mongodb mongosh --quiet -u orderflow -p orderflow audit_catalog --authenticationDatabase admin --eval "db.events.countDocuments({event_id: '$id'})" }
```

1. **MongoDB vuelve a tiempo.** El consumidor registra `events.message.retry_scheduled` y, al volver
   la base, `events.event.recorded`. `Find-Event` responde `1`.

   ```powershell
   docker compose stop mongodb
   $saved = Publish-Event
   Start-Sleep 7
   docker compose start mongodb
   Start-Sleep 25
   Find-Event $saved
   ```

2. **MongoDB no vuelve.** Tras tres `retry_scheduled` aparece `events.message.retries_exhausted` y la
   cola `.dead` suma un mensaje.

   ```powershell
   docker compose stop mongodb
   $lost = Publish-Event
   Start-Sleep 45
   Get-Count "audit-catalog.events.dead"
   docker compose up -d --wait mongodb
   Find-Event $lost
   ```

3. **Devolver los mensajes de `.dead`** una vez resuelta la causa, con el plugin shovel de RabbitMQ.
   Vuelven a la cola principal con todos sus reintentos, y `Find-Event` pasa de `0` a `1`.

   ```powershell
   docker compose exec rabbitmq rabbitmq-plugins enable rabbitmq_shovel
   $shovel = @{ value = @{ "src-protocol" = "amqp091"; "src-uri" = "amqp://"; "src-queue" = "audit-catalog.events.dead"
       "dest-protocol" = "amqp091"; "dest-uri" = "amqp://"; "dest-queue" = "audit-catalog.events"; "src-delete-after" = "queue-length" } }
   Invoke-RestMethod "$api/parameters/shovel/%2F/devolver-dead" -Method Put -Headers $auth -ContentType "application/json" -Body ($shovel | ConvertTo-Json)
   Start-Sleep 10
   Find-Event $lost
   ```

4. **Mensaje malformado.** Aparece `events.message.rejected` de inmediato, sin reintentos, y `.dead`
   suma un mensaje.

   ```powershell
   Publish-Body "malformado" "{"
   Start-Sleep 2
   Get-Count "audit-catalog.events.dead"
   ```

5. **RabbitMQ caído.** El consumidor no termina: registra `events.consumer.unavailable` con
   `dependency: rabbitmq`, reintenta y vuelve a `events.consumer.ready`. `/health` informa
   `degraded` durante la caída y `ok` después. Antes hay que levantar la API en una **terminal 3**:

   ```powershell
   cd backend/audit-catalog
   uv run --env-file ../../.env uvicorn audit_catalog.infrastructure.api.app:create_app --factory --port 8001 --ws-max-size 16384
   ```

   Y en la terminal 2:

   ```powershell
   docker compose stop rabbitmq
   Start-Sleep 10
   Invoke-RestMethod http://localhost:8001/health | ConvertTo-Json
   docker compose up -d --wait rabbitmq
   Start-Sleep 35
   Invoke-RestMethod http://localhost:8001/health | ConvertTo-Json
   $after = Publish-Event
   Start-Sleep 3
   Find-Event $after
   ```

## Línea de tiempo de auditoría

`GET /orders/{order_id}/timeline` devuelve los eventos de una orden en el orden en que ocurrieron:
`OrderCreated`, `OrderPaid`, `OrderCancelled`, `OrderDispatched`, `OrderDelivered`,
`OrderDeliveryFailed`, `OrderRetracted`, `OrderReturned` y `RefundRequested`. Los eventos de
producto no aparecen. Cada evento trae `event_id`, `event_type`, `event_version`, `position`, `occurred_at`, `recorded_at`, `correlation_id` y
`payload`.

```json
{"order_id": "5f877441-…", "events": [
  {"position": 51, "event_type": "OrderCancelled", "occurred_at": "2026-12-16T12:31:08.979000Z", "...": "..."},
  {"position": 52, "event_type": "RefundRequested", "occurred_at": "2026-12-16T12:31:08.979000Z", "...": "..."}
]}
```

**Cómo se ordena.** orders-inventory publica en cada mensaje la `position` de su outbox. Los eventos
de una orden se guardan con la orden bloqueada, así que su `position` sigue el orden en que
ocurrieron. `occurred_at` no basta: al cancelar una orden pagada, `OrderCancelled` y
`RefundRequested` toman el instante uno tras otro en la misma transacción y pueden quedar con el
mismo, porque MongoDB lo guarda en milisegundos y el reloj puede repetirse o retroceder.
`recorded_at` tampoco: un evento que esperó un
reintento se registra después que los siguientes. La regla vive en el dominio
(`domain/events.py`, `chronological`):

1. Primero los eventos sin `position`, por `occurred_at` y luego por `event_id`. Son los que se
   publicaron antes de que el mensaje la trajera (siguen pudiendo llegar desde `.dead` o una cola de
   reintento). El relay publica en orden de `position`, así que son anteriores a todos los que sí la
   traen. Si dos de ellos empatan en `occurred_at`, el desempate por `event_id` da siempre el mismo
   resultado, pero no asegura cuál ocurrió primero.
2. Después los demás, por `position`.

**Orden de despliegue.** La regla 1 supone que ningún evento que trae `position` quedó guardado sin
ella. Por eso el consumidor de audit-catalog se despliega antes que el relay de orders-inventory (o
junto con él), y nunca se vuelve el relay a una versión que no publique `position`. Un consumidor
anterior a esta versión ignora el campo: si recibiera mensajes nuevos, esos eventos quedarían como
antiguos y podrían salir antes que otros anteriores de la misma orden.

| Respuesta | Cuándo |
|-----------|--------|
| 200 | Hay al menos un evento de la orden. |
| 404 `OrderTimelineNotFoundError` | No hay ninguno. La auditoría no distingue una orden que no existe de una cuyos eventos todavía no llegan. |
| 503 `StoreUnavailableError` | MongoDB falla o no responde (el cliente corta cada operación a los 2 segundos). El detalle queda en el log `timeline.store.unavailable` (`WARNING`), no en la respuesta. |

El `order_id` se acepta como lo escribe orders-inventory (UUID en minúsculas con guiones), en
mayúsculas o sin guiones: se normaliza antes de buscar y la respuesta lo devuelve normalizado.

Los errores tienen el mismo cuerpo que en orders-inventory: `{"error": "...", "detail": "..."}`. La
lectura no usa RabbitMQ: con el broker caído la línea de tiempo sigue respondiendo.

### Cómo verificar

En PowerShell, desde la raíz del repositorio, con `.env` copiado de `.env.example`. Cada proceso va
en su propia terminal y queda corriendo:

```powershell
# Terminal 1: infraestructura, esquema, catálogo de ejemplo y API de orders-inventory (puerto 8000)
docker compose up -d --wait
cd backend/orders-inventory
uv run --env-file ../../.env alembic upgrade head
uv run --env-file ../../.env orders-inventory-tenant
uv run --env-file ../../.env orders-inventory-seed
uv run --env-file ../../.env uvicorn orders_inventory.infrastructure.api.app:create_app --factory
```

```powershell
# Terminal 2: relay del outbox
cd backend/orders-inventory
uv run --env-file ../../.env orders-inventory-relay
```

```powershell
# Terminal 3: consumidor de auditoría
cd backend/audit-catalog
uv run --env-file ../../.env audit-catalog-consumer
```

```powershell
# Terminal 4: API de audit-catalog (puerto 8001)
cd backend/audit-catalog
uv run --env-file ../../.env uvicorn audit_catalog.infrastructure.api.app:create_app --factory --port 8001 --ws-max-size 16384
```

**Terminal 5.** Una función que crea una orden y la paga:

```powershell
function New-PaidOrder($sku) {
    $body = @{ items = @(@{ sku = $sku; quantity = 1 }) } | ConvertTo-Json -Depth 3
    $order = Invoke-RestMethod http://localhost:8000/orders -Method Post -ContentType "application/json" `
        -Headers @{ "Idempotency-Key" = [guid]::NewGuid().ToString() } -Body $body
    $id = $order.order_id
    $token = (Invoke-RestMethod "http://localhost:8000/orders/$id/payment-transactions" -Method Post).token
    Invoke-RestMethod "http://localhost:8000/simulated-webpay/payments" -Method Post -ContentType "application/json" `
        -Body (@{ token = $token; approve = $true } | ConvertTo-Json) | Out-Null
    Invoke-RestMethod "http://localhost:8000/orders/$id/payment" -Method Post -ContentType "application/json" `
        -Body (@{ token = $token } | ConvertTo-Json) | Out-Null
    $id
}
function Show-Timeline($id) {
    (Invoke-RestMethod "http://localhost:8001/orders/$id/timeline").events | Format-Table position, event_type, occurred_at
}
```

1. **Cancelar una orden pagada.** En el ejemplo, `OrderCancelled` y `RefundRequested` quedaron con
   el mismo `occurred_at` y salen en orden de `position`. Las posiciones que faltan son eventos del
   producto, que no forman parte de la línea de tiempo: `StockReserved` (47) y `StockReleased` (50).

   ```powershell
   $cancelled = New-PaidOrder "AND-GOR-009"
   Invoke-RestMethod "http://localhost:8000/orders/$cancelled/cancellation" -Method Post `
       -ContentType "application/json" -Body '{"reason": "CUSTOMER"}' | Out-Null
   Start-Sleep 5
   Show-Timeline $cancelled
   ```

   ```text
   position event_type      occurred_at
   -------- ----------      -----------
         48 OrderCreated    2026-12-16T12:31:08.862000Z
         49 OrderPaid       2026-12-16T12:31:08.955000Z
         51 OrderCancelled  2026-12-16T12:31:08.979000Z
         52 RefundRequested 2026-12-16T12:31:08.979000Z
   ```

2. **Despachar, entregar, retractar y recibir la devolución.** Aquí faltan
   `StockReserved` (53) y los `StockAdjusted` del despacho y del reingreso (56 y 60).

   ```powershell
   $returned = New-PaidOrder "AND-TER-051"
   Invoke-RestMethod "http://localhost:8000/orders/$returned/dispatch" -Method Post -ContentType "application/json" `
       -Body '{"courier": "Chilexpress", "tracking_number": "CX-123"}' | Out-Null
   Invoke-RestMethod "http://localhost:8000/orders/$returned/deliver" -Method Post | Out-Null
   Invoke-RestMethod "http://localhost:8000/orders/$returned/retract" -Method Post | Out-Null
   Invoke-RestMethod "http://localhost:8000/orders/$returned/receive-return" -Method Post | Out-Null
   Start-Sleep 5
   Show-Timeline $returned
   ```

   ```text
   position event_type      occurred_at
   -------- ----------      -----------
         54 OrderCreated    2026-12-16T12:31:24.623000Z
         55 OrderPaid       2026-12-16T12:31:24.688000Z
         57 OrderDispatched 2026-12-16T12:31:24.707000Z
         58 OrderDelivered  2026-12-16T12:31:24.724000Z
         59 OrderRetracted  2026-12-16T12:31:24.738000Z
         61 OrderReturned   2026-12-16T12:31:24.752000Z
         62 RefundRequested 2026-12-16T12:31:24.752000Z
   ```

3. **Orden sin eventos:** 404.

   ```powershell
   curl.exe -s http://localhost:8001/orders/no-existe/timeline
   ```

4. **MongoDB caído:** 503 en unos segundos; al volver, la línea de tiempo responde otra vez.

   ```powershell
   docker compose stop mongodb
   curl.exe -s -w " %{http_code}`n" "http://localhost:8001/orders/$cancelled/timeline"
   docker compose up -d --wait mongodb
   Show-Timeline $cancelled
   ```

5. **RabbitMQ caído:** la línea de tiempo sigue respondiendo.

   ```powershell
   docker compose stop rabbitmq
   Show-Timeline $cancelled
   docker compose up -d --wait rabbitmq
   ```

Las pruebas que cubren lo mismo: `tests/contracts/event_reader_contract.py` (el mismo contrato
contra el doble en memoria y contra MongoDB, con eventos registrados al revés y eventos sin
`position`), `tests/unit/domain/test_timeline.py`, `tests/integration/test_order_timeline.py`
(documentos antiguos sin el campo y uso del índice), `tests/integration/test_api_outage.py`
(MongoDB y RabbitMQ caídos) y `test_mongodb_failing_while_running_loses_nothing` en
`tests/integration/test_consumer.py` (un evento que espera su reintento queda en su lugar).

## Catálogo con atributos dinámicos

Cada producto del catálogo guarda su imagen y atributos libres (color, talla, garantía…) que el negocio define
sobre la marcha, sin un esquema fijo ni migraciones. Las reglas viven en el dominio
(`domain/catalog.py`):

> **El catálogo nunca es fuente de precio ni de stock.** El precio, la moneda y el stock de un
> producto se leen siempre de orders-inventory. Los atributos del catálogo son texto descriptivo
> que escribe quien carga el producto. Por eso las etiquetas son libres y solo se bloquean los
> nombres reservados de abajo: un sinónimo como `existencias` o `costo` no se rechaza, pero
> tampoco reemplaza al dato real.

| Regla | Detalle |
|-------|---------|
| Nombre | En singular (`talla`, no `tallas`). Minúsculas, dígitos y `_`, empieza con una letra, hasta 40 caracteres. Nunca trae `.`, `$` ni caracteres nulos, que MongoDB interpretaría como rutas u operadores. |
| Reservados | El SKU, el nombre, el precio, la moneda y el stock los administra orders-inventory, y el catálogo no guarda una segunda copia: se rechazan `sku`, `name`/`nombre`, `price`/`precio`, `currency`/`moneda` y `stock`, en singular y en plural (`precios`, `currencies`, `stocks`…) y sin distinguir mayúsculas, y todo nombre que empiece con uno de ellos seguido de `_` (`stock_actual`, `precios_oferta`; para `sku` y `name`/`nombre` solo el nombre exacto). Los atributos se nombran siempre en singular, así que el plural de un nombre reservado es el mismo dato. Nombres que solo se parecen, como `sku_proveedor`, `nombre_corto` o `preciosa`, se admiten. |
| Valor | Texto (1 a 500 caracteres, sin espacios a los extremos, Unicode válido), entero (±9007199254740991, lo que JavaScript representa sin perder precisión), decimal finito, booleano o lista de 1 a 20 textos. Un booleano nunca se toma como número, y cada valor vuelve con su tipo: `true`, `1`, `1.5` y `"1"` son distintos. |
| Límite | Hasta 50 atributos por producto. |
| Mensajes | El valor recibido se muestra recortado a 60 caracteres: un nombre enorme no vuelve entero en la respuesta. |
| Imagen | Opcional: dirección (`url`) y texto alternativo (`alt`), siempre juntos. La dirección sigue las reglas de las [imágenes de marca](#marca-por-tenant) (URL `https` o ruta del panel, sin descargarla) y además debe ser WebP: termina en `.webp`, en minúsculas y sin `?` ni `#`. El texto, de 1 a 200 caracteres visibles, dice qué muestra la foto a quien no puede verla. |
| SKU | El mismo formato que orders-inventory (3 a 32 mayúsculas, dígitos o guiones); se acepta en minúsculas. |

| Ruta | Qué hace | Errores |
|------|----------|---------|
| `POST /catalog/products` | Agrega un SKU con sus atributos iniciales (pueden ser ninguno) y su imagen, si trae. 201. | 409 si ya está |
| `GET /catalog/products?limit=&after=` | Lista por orden de SKU, de a `limit` (1 a 100, 50 por defecto); `next_after` pide la página siguiente. | |
| `GET /catalog/products/{sku}` | El producto con su imagen (`null` si no tiene) y sus atributos, ordenados por nombre. | 404 |
| `PUT /catalog/products/{sku}/attributes` | Deja exactamente los atributos enviados. No toca la imagen. | 404, 409 |
| `PATCH /catalog/products/{sku}/attributes` | Agrega o cambia los enviados y quita los que vienen en `null`. | 404, 409 |
| `DELETE /catalog/products/{sku}/attributes/{name}` | Quita un atributo. 204. | 404 si no lo tiene |
| `PUT /catalog/products/{sku}/image` | Pone la imagen o reemplaza la que tenía: `{"url", "alt"}`. | 404, 409 |
| `DELETE /catalog/products/{sku}/image` | La quita. 204, también si no tenía. | 404, 409 |
| `DELETE /catalog/products/{sku}` | Quita el SKU del catálogo. 204. | 404 |

Todas responden 422 si algo no cumple las reglas o el esquema y 503 si MongoDB no responde (el
detalle queda en el log `catalog.store.unavailable`, `WARNING`), con el mismo cuerpo
`{"error", "detail"}` que el resto de la API. Una ruta futura sin tag conocido también responde
503, con el log `api.store.unavailable`. No usan RabbitMQ: con el broker caído el catálogo
sigue funcionando.

```json
{"sku": "TSH-001", "attributes": {"apto_lavadora": true, "color": "rojo", "talla": ["S", "M", "L"]},
 "image": {"url": "https://cdn.example.com/productos/polera.webp", "alt": "Polera roja de manga corta"}}
```

**Producto sin imagen.** La API entrega `null` y el panel muestra su imagen genérica. Lo resuelve el
panel porque también la necesita cuando el producto no está en el catálogo, cuando audit-catalog no
responde o cuando la foto no carga.

**Datos de ejemplo.** `make seed` agrega ocho productos con foto y atributos, los mismos SKU que carga
orders-inventory; los otros tres de ese servicio quedan sin foto a propósito. Es repetible y no pisa
cambios. Sin `make`, desde esta carpeta: `uv run --env-file ../../.env audit-catalog-seed`. El origen
y la licencia de cada foto están en
[`LICENCIAS.md`](../../frontend/apps/shell/public/assets/products/LICENCIAS.md).

**Tenant.** Cada tenant tiene su propio catálogo: el mismo SKU puede estar en dos tenants con
atributos distintos. La plataforma todavía no identifica al tenant de una petición, así que la
API usa siempre `default`. Lo resuelve una sola dependencia (`current_tenant` en
`infrastructure/api/catalog.py`): cuando exista la identificación del tenant se cambia solo ella.

**En MongoDB.** Colección `catalog`, un documento por producto, con `_id` = `<tenant>/<SKU>`:

```json
{"_id": "default/TSH-001", "tenant_id": "default", "sku": "TSH-001",
 "revision": "5f0c9a…", "attributes": {"color": "rojo", "talla": ["S", "M", "L"]},
 "image": {"url": "https://cdn.example.com/productos/polera.webp", "alt": "Polera roja de manga corta"}}
```

- La unicidad por tenant y SKU la da el índice de `_id`, que MongoDB crea siempre: no depende de
  crear índices al arrancar, así que la API sigue arrancando con MongoDB caído.
- Los productos guardados antes de la v0.4.0 no tienen el campo `image` y se leen sin imagen; no hay que
  migrar nada. Al actualizar, detener la API anterior: si cambia un producto después de que la nueva le
  puso la foto, la borra.
- Las páginas de un tenant se leen por el mismo índice, ya ordenadas por SKU.
- **Cambios simultáneos:** cada cambio lee el producto, lo valida en el dominio y lo guarda solo si
  `revision` no cambió entretanto. `revision` es un valor al azar que se renueva en cada escritura,
  no un contador: así, si el producto se borra y se crea de nuevo mientras un cambio está en curso,
  ese cambio no coincide con el producto nuevo y no lo pisa. Si cambió, espera un tiempo al azar, vuelve a leer y aplica el
  cambio sobre lo nuevo, hasta 10 veces; después responde 409 `CatalogUpdateConflictError` sin
  cambiar nada. Así ningún cambio pisa a otro y el tope de 50 atributos se cumple siempre.

### Cómo verificar

En PowerShell, desde la raíz del repositorio, con `.env` copiado de `.env.example`. Un solo comando
levanta MongoDB y RabbitMQ (y espera a que estén sanos), arranca la API de audit-catalog en un
puerto libre y recorre el catálogo:

```powershell
make verify-catalog
```

Sin `make` (por ejemplo, en Windows), los mismos dos pasos:

```powershell
docker compose up -d --wait
cd backend/audit-catalog; uv run --env-file ../../.env python -m scripts.verify_catalog
```

La API se conecta a MongoDB y a RabbitMQ a través de dos proxys TCP que el recorrido corta y
restablece: así simula cada caída sin detener los contenedores, que pueden estar en uso. Trabaja
en su propia base, `audit_catalog_verificacion_` más un sufijo único, que borra al terminar, también
si falla un paso: se pueden correr varios recorridos a la vez. Solo queda, para borrarla a mano, si
el proceso se corta a la fuerza o MongoDB no responde al final. Cada paso muestra la respuesta y si
era la esperada (también compara el cuerpo de `/health` en cada caída y, al volver MongoDB, el del
producto con el de antes); termina con `Todo como se esperaba.` o con código 1:

```text
[OK ] Crear el producto con sus atributos: 201 (esperado 201)
[OK ] Crear el mismo SKU otra vez: 409 (esperado 409)
[OK ] Cambiar, agregar y quitar (null): 200 (esperado 200)
[OK ] Quitar un atributo: 204 (esperado 204)
[OK ] Poner la imagen: 200 (esperado 200)
[OK ] Cambiar un atributo no toca la imagen: 200 (esperado 200)
[OK ] Leer el producto: 200 (esperado 200)
[OK ] Listar el catálogo: 200 (esperado 200)
[OK ] Atributo reservado (price): 422 (esperado 422)
[OK ] Precio y moneda en español: 422 (esperado 422)
[OK ] Plural reservado (precios): 422 (esperado 422)
[OK ] Prefijo reservado (stock_actual): 422 (esperado 422)
[OK ] Objeto anidado: 422 (esperado 422)
[OK ] Nombre con punto: 422 (esperado 422)
[OK ] Entero fuera de rango: 422 (esperado 422)
[OK ] Imagen que no es WebP: 422 (esperado 422)
[OK ] Imagen WebP sin https: 422 (esperado 422)
[OK ] Imagen sin texto alternativo: 422 (esperado 422)
[OK ] Leer con MongoDB caído: 503 (esperado 503) en 2.0 s
[OK ] Cambiar con MongoDB caído: 503 (esperado 503)
[OK ] Health informa MongoDB caído: 200 (esperado 200)
[OK ] Leer al volver MongoDB (nada cambió): 200 (esperado 200)
[OK ] Health informa RabbitMQ caído: 200 (esperado 200)
[OK ] Cambiar con RabbitMQ caído: 200 (esperado 200)
[OK ] Quitar la imagen: 204 (esperado 204)
[OK ] Leer el producto sin imagen: 200 (esperado 200)
[OK ] Borrar el producto: 204 (esperado 204)
[OK ] Leer el producto borrado: 404 (esperado 404)
```

(La salida real muestra además, bajo cada paso, el cuerpo de la respuesta.)

Las pruebas que cubren lo mismo: `tests/unit/domain/test_catalog.py` (reglas, con mensajes
exactos y mutation testing), `tests/contracts/catalog_repository_contract.py` (el mismo contrato
contra el doble en memoria y contra MongoDB, incluidos los tipos de cada valor y tenants con nombres
parecidos), `tests/integration/test_catalog_store.py` (unicidad en una base recién creada, uso del
índice y dos escritores simultáneos que no se pisan) y `tests/integration/test_api_outage.py`
(MongoDB que se cae con la API en marcha y vuelve, y RabbitMQ caído).

## Marca por tenant

Cada tenant tiene su marca: nombre, colores, íconos, imágenes, fuentes, redondeo y esquema claro u
oscuro. El frontend la lee al iniciar. Los tokens y su uso están en
[`docs/ui-spec.md`](../../docs/ui-spec.md#31-tokens-de-marca-contrato-para-la-312) (§3.1), con dos
marcas de ejemplo en [`brand-tokens.example.json`](../../docs/ui/brand-tokens.example.json); las
reglas viven en `domain/brand.py`.

| Ruta | Qué hace |
|------|----------|
| `GET /tenants/{id}/brand` | La marca completa. Los tokens que el tenant no definió traen el valor de la marca por defecto de OrderFlow. |
| `PUT /tenants/{id}/brand` | Reemplaza la marca con los tokens enviados y responde cómo queda. El que no viene vuelve al valor por defecto; `{}` quita la marca propia. La última escritura gana. |

Las dos responden 422 si el identificador del tenant no es válido y 503 si MongoDB no responde (log
`brand.store.unavailable`, `WARNING`). No usan RabbitMQ.

- **Un tenant sin marca responde 200 con la marca por defecto, no 404.** audit-catalog no sabe qué
  tenants existen, porque los crea orders-inventory: cualquier identificador válido tiene marca.
- **Validación (422, un mensaje por token, hasta 10):** tokens desconocidos, colores que no son
  `#RRGGBB`, imágenes que no son una URL `https` ni una ruta del panel (empieza con `/`), fuentes con
  caracteres que podrían cerrar la declaración CSS. La moneda y las políticas no son parte de la
  marca: están en `/tenants/{id}` de orders-inventory.
- **Contraste WCAG AA:** 4,5:1 para texto y 3:1 para el foco y los resaltados. Se mide con los valores
  por defecto puestos: cambiar solo `colors.text` a blanco se rechaza. Al leer no se vuelve a medir.
- **Una marca guardada siempre se puede leer:** si las reglas cambian, el token que ya no se admite
  toma el valor por defecto.
- **Las imágenes no se descargan para revisarlas**, porque pedir desde el servidor una URL ajena
  abriría el acceso a la red interna. El panel debe mostrarlas con `<img>`, que no ejecuta los
  scripts de un SVG.
- **Sin autenticación hasta la 4.11**, como el resto de la API: hoy cualquiera que llegue a ella puede
  cambiar una marca.

**En MongoDB.** Colección `brands`, un documento por tenant con solo los tokens propios. El tenant es
el `_id`, así que la unicidad no depende de crear índices al arrancar:

```json
{"_id": "tienda-andes", "tokens": {"display_name": "Tienda Andes",
 "colors": {"primary": "#7A1F3D"}, "icons": {"logo": "https://cdn.example.com/tienda-andes/logo.svg"}}}
```

### Cómo verificar

En PowerShell, desde la raíz del repositorio, con `.env` copiado de `.env.example`:

```powershell
make verify-brand
```

Sin `make`, los mismos dos pasos:

```powershell
docker compose up -d --wait
cd backend/audit-catalog; uv run --env-file ../../.env python -m scripts.verify_brand
```

Funciona como el recorrido del catálogo (base propia, caídas simuladas con proxys) y termina con
`Todo como se esperaba.` o con código 1:

```text
[OK ] Sin marca propia: la de OrderFlow: 200 (esperado 200)
[OK ] Guardar la marca de Tienda Andes: 200 (esperado 200)
[OK ] Leerla completa: 200 (esperado 200)
[OK ] La de default no cambió: 200 (esperado 200)
[OK ] Texto blanco sobre fondo claro: 422 (esperado 422)
[OK ] Color con nombre y token desconocido: 422 (esperado 422)
[OK ] Imagen data:: 422 (esperado 422)
[OK ] Moneda (no es parte de la marca): 422 (esperado 422)
[OK ] Tras los rechazos nada cambió: 200 (esperado 200)
[OK ] Leer con MongoDB caído: 503 (esperado 503) en 2.0 s
[OK ] Guardar con MongoDB caído: 503 (esperado 503)
[OK ] Leer al volver MongoDB (nada cambió): 200 (esperado 200)
[OK ] Health informa RabbitMQ caído: 200 (esperado 200)
[OK ] Guardar con RabbitMQ caído: 200 (esperado 200)
[OK ] Guardar una marca vacía: 200 (esperado 200)
```

(La salida real muestra además, bajo cada paso, el cuerpo de la respuesta.)

Las pruebas que cubren lo mismo: `tests/unit/domain/test_brand.py`,
`tests/unit/contracts/test_brand_tokens.py` (la API y el archivo de ejemplo del frontend usan los
mismos tokens), `tests/contracts/brand_repository_contract.py`, `tests/integration/test_brand_store.py`
y `tests/integration/test_api_outage.py`.

## Conexión en vivo (`/ws`)

La API también expone `ws://localhost:8001/ws`: el navegador se suscribe a una orden, al stock o a
los SKU de su carrito y recibe los eventos nuevos sin recargar; si se corta, reanuda con `resume`
en cualquier instancia y recibe lo que se perdió. El protocolo (mensajes, códigos de error,
reanudación, heartbeat y cierres) está en [`docs/live-protocol.md`](../../docs/live-protocol.md);
la decisión de usar WebSocket frente a Server-Sent Events, en el
[ADR 0004](../../docs/adr/0004-websocket-para-actualizaciones-en-vivo.md), y la de reanudar desde
el historial de cada instancia, en el [ADR 0005](../../docs/adr/0005-reanudacion-del-canal-en-vivo.md).

- **De dónde salen los eventos.** Del consumidor, después de guardarlos: por cada evento que
  registra en MongoDB (o que reconoce como repetido) publica una copia en el exchange `fanout`
  `audit-catalog.events.recorded` y recién entonces hace el ack. Cada instancia de la API declara
  al arrancar su propia cola `audit-catalog.live.<id>`, exclusiva y no durable, enlazada solo a
  ese exchange; RabbitMQ la borra cuando la instancia se desconecta. La API nunca se engancha al
  exchange de dominio `orderflow.events`: el relay da un evento por publicado si llega a alguna
  cola, y así esa respuesta depende solo de la cola de auditoría. Sin ella (instalación nueva, con
  la API arriba y el consumidor sin arrancar), el broker devuelve el evento y el relay lo deja
  pendiente. Consecuencias: lo que llega en vivo ya está en la línea de tiempo REST, y sin el
  consumidor (o con MongoDB caído) no hay avisos en vivo. Cada mensaje se confirma al repartirlo y
  el broker entrega como máximo 100 sin confirmar: si la instancia se atrasa, lo pendiente espera
  en la cola (hasta 10 000 mensajes; se descartan los más antiguos) y no en la memoria del proceso.
  El nombre del exchange se forma con `AUDIT_EVENTS_QUEUE` más `.recorded`: la API y el consumidor
  deben tener el mismo valor, o los avisos no llegan (sin error).
- **Escalado.** Con N instancias, cada una tiene su cola en vivo y recibe todos los eventos. Se
  prueba con tres instancias en procesos
  separados (`tests/integration/test_live_scaling.py`).
- **Reanudación.** Cada instancia guarda los últimos 10 000 eventos que leyó, en el orden de su
  cola (el mismo en todas). `resume` restaura las suscripciones que puede (las órdenes que no se
  pueden validar van en `failed`) y reenvía el estado de lo que cambió: el último precio y el
  último disponible de cada SKU y todos los eventos de cada orden, hasta 50 mensajes. Si no puede
  (evento desconocido, RabbitMQ caído o perdido después de él, o son más), responde
  `complete: false` y el panel vuelve a leer por REST. El cliente informa también
  el canal por el que recibió su último evento, para no perder el aviso del carrito de un
  evento de producto (stock o precio) cortado entre sus dos entregas.
- **Capas.** `application/live.py` decide a qué canales va cada evento, reparte entre los
  suscriptores y calcula lo que se perdió un cliente (`LiveHub`, `RecentEvents`, sin dependencias
  de infraestructura). `infrastructure/live/` tiene el
  protocolo validado con pydantic (`protocol.py`), la conexión de cada cliente (`websocket.py`) y
  la lectura de RabbitMQ (`feed.py`).
- **Con MongoDB caído:** suscribirse a una orden responde `store_unavailable` sin cerrar la
  conexión (la orden no se puede validar), y un `resume` restaura todo lo demás y lista esas
  órdenes en `failed`; el canal `stock`, el carrito y el `ping` siguen funcionando. Los avisos
  llegan mientras el consumidor pueda guardar: si MongoDB está caído también para él, no sale
  ninguno hasta que vuelva, y entonces salen en el orden en que se guardan.
- **Cuentas regresivas:** el tiempo restante no viaja por la conexión en vivo; sale de
  `seconds_left` en las respuestas REST de orders-inventory. `OrderPaid` y `OrderCancelled`
  (`PAYMENT_EXPIRED`) por el canal de la orden detienen la cuenta (detalle en
  `docs/live-protocol.md`).
- **Con RabbitMQ caído:** la conexión sigue abierta y responde. La instancia registra
  `live.feed.unavailable` y vuelve a conectar con una espera que se duplica de 1 a 30 s
  (`live.feed.ready` al lograrlo). Los eventos publicados durante la caída no le llegan: olvida su
  historial al cortarse, un `resume` durante la caída o desde antes de ella responde
  `complete: false`, y las conexiones que siguieron abiertas no reciben lo del intervalo (ver los
  límites en `docs/live-protocol.md`).
- **Límites por conexión:** 50 suscripciones (el carrito cuenta como una, con hasta 150 SKU),
  mensajes de hasta 12 288 bytes (uvicorn se levanta con
  `--ws-max-size 16384` para no recibir frames enormes) y 500 mensajes sin enviar: un cliente que no
  lee se cierra con 4429.
- **Origen:** si el navegador abre `/ws` desde una página que no está en `ALLOWED_ORIGINS`, recibe un
  403 sin que la conexión se acepte.
- **Logs:** `live.connection.rejected` con el `origin` rechazado. `live.feed.failed` (`ERROR`) si la lectura de RabbitMQ termina por un error que no es
  de conexión: la API sigue arriba, pero no reparte eventos hasta reiniciarla. `live.connection.opened`, `live.connection.closed`, `live.connection.closed_by_server`
  (con `close_code` 4408 o 4429), `live.message.rejected` (con `code`), `live.connection.resumed`
  (con `complete` y `replayed`), `live.resume.incomplete` (con el motivo),
  `live.cart.event_ignored` y `live.store.unavailable`, cada uno con `connection_id` y el último
  `ack` del cliente. Nunca registran el contenido de los
  mensajes.

### Cómo verificar

En PowerShell, desde la raíz del repositorio, con `.env` copiado de `.env.example`. Un solo comando
levanta MongoDB y RabbitMQ, arranca dos instancias de la API en puertos libres y recorre el
protocolo con un cliente WebSocket real:

El recorrido hace de consumidor: anuncia eventos como si ya estuvieran guardados, para recorrer
el protocolo y las caídas de la API. El camino completo relay → consumidor → API lo prueban
`tests/integration/test_live.py` y el e2e.

```powershell
make verify-live
```

Sin `make`, los mismos dos pasos:

```powershell
docker compose up -d --wait
cd backend/audit-catalog; uv run --env-file ../../.env python -m scripts.verify_live
```

Trabaja en su propia base (`audit_catalog_verificacion_…`) y su propio exchange
(`orderflow.events.verificacion.…`), ambos con un sufijo único, así que sus eventos de prueba no
llegan a la auditoría real ni a otro recorrido; borra ambos al terminar, con las mismas salvedades
que el recorrido del catálogo (el exchange queda si es RabbitMQ el que no responde). La API se
conecta a MongoDB y RabbitMQ a través de proxys TCP que el recorrido corta y restablece, y usa un
heartbeat de 3 s para no esperar los 90 s reales. Termina con
`Todo como se esperaba.` o con código 1:

```text
== Orígenes ==
[OK ] El panel (http://localhost:4200) se conecta
[OK ] Una página de otro sitio recibe 403 y no se conecta
== Dos instancias ==
[OK ] El mismo ajuste de stock llega a un cliente de cada instancia
== Protocolo ==
[OK ] ping recibe pong con el mismo id y la hora del servidor
[OK ] Suscribirse a una orden conocida
[OK ] Suscribirse al stock
[OK ] Orden sin eventos: error order_not_found
[OK ] JSON inválido: error invalid_message
[OK ] Tipo desconocido: error invalid_message
[OK ] La conexión sigue abierta tras los errores
== Eventos en vivo ==
[OK ] OrderPaid de la orden llega por su canal
[OK ] El evento de otra orden no llega; el de stock sí
[OK ] Desuscribirse de la orden
[OK ] Tras desuscribirse no llegan sus eventos
[OK ] El canal stock también trae los cambios de precio
== Avisos del carrito ==
[OK ] Suscribir el carrito con sus SKU (quedan en mayúsculas)
[OK ] price_changed con el precio anterior y el nuevo
[OK ] stock_changed con el disponible actual
[OK ] Quitar un producto actualiza la suscripción
[OK ] Ya no llegan avisos del producto quitado
== Reanudación en otra instancia ==
[OK ] resume en la otra instancia: completo, 2 mensajes (el despacho y el último precio)
[OK ] Llegan en orden: el despacho y solo el precio vigente
[OK ] Después no queda nada repetido en camino
== MongoDB caído ==
[OK ] Suscribirse a una orden: error store_unavailable
[OK ] La conexión sigue abierta
[OK ] resume sin MongoDB: restaura el carrito y lista la orden como fallida
== RabbitMQ caído y de vuelta ==
[OK ] resume durante el corte: complete=false (no sabe qué se pierde)
[OK ] Con RabbitMQ caído la conexión responde
[OK ] Al volver RabbitMQ los eventos llegan de nuevo
[OK ] resume desde antes del corte: complete=false (el panel vuelve a leer por REST)
== Heartbeat ==
[OK ] Cliente que no envía nada: cerrado con 4408 a los 3.0 s
Todo como se esperaba.
```

(La salida real muestra además, bajo cada paso, el mensaje recibido.)

Las pruebas que cubren lo mismo: `tests/unit/application/test_live.py` (canales, reparto,
historial y cálculo de lo perdido), `tests/unit/infrastructure/live/` (validación de cada mensaje,
avisos del carrito, `resume` y su carrera con los eventos que llegan mientras valida, límites,
cliente lento y reintentos de la lectura), `tests/integration/test_live.py` y
`test_live_scaling.py` (uvicorn real con clientes `websockets`, MongoDB y RabbitMQ reales, cada uno
caído a través de un proxy TCP; tres instancias en procesos separados con reanudación de una a
otra; avisos que llegan solo a los carritos con ese SKU; la cola de auditoría con una copia de cada
evento) y, de punta a punta, `e2e/tests/test_live_updates.py` (cambio de precio y ajuste de stock
por la API de orders-inventory, y una orden que reserva la última unidad y vence sin pago: el
carrito recibe el disponible en 0 y de vuelta en 1, y `OrderCancelled` con `PAYMENT_EXPIRED` llega
por el canal de la orden).

## Calidad

Mismos gates que orders-inventory, en local (`make lint`, `make test`) y en el CI: Ruff (lint y
formato), mypy `strict`, pytest con cobertura del 100% de líneas y ramas y mutation testing del
dominio (`make mutation`).

`tests/integration/test_consumer.py` corre el consumidor contra MongoDB y RabbitMQ reales a través
de un proxy TCP que corta y restablece cada servicio, al arrancar y en marcha.

Cada ejecución de las pruebas de integración usa su propia base de MongoDB (`audit_catalog_tests_` más
un sufijo único) y la elimina al terminar, así que se pueden correr varias a la vez contra los
mismos servicios (desde la misma carpeta, con `--no-cov`: comparten el archivo de cobertura). Si el
proceso se corta a la fuerza o MongoDB no responde al final, la base queda y se borra a mano.
