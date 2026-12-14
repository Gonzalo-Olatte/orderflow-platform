# audit-catalog

Servicio de lectura y trazabilidad de OrderFlow. Consume los eventos de dominio desde RabbitMQ de forma
idempotente (índice único por `event_id`), construye la línea de tiempo de auditoría de cada orden y
administra atributos dinámicos de productos sin esquema rígido.

**Stack:** FastAPI · MongoDB · RabbitMQ

## Capas (Arquitectura Hexagonal + DDD)

El código vive en `src/audit_catalog/` (src layout estándar de Python) y se importa como
`audit_catalog.<capa>`. La estructura y las herramientas son las mismas de orders-inventory.

| Capa              | Responsabilidad                                                              |
|-------------------|------------------------------------------------------------------------------|
| `domain/`         | Entidades, value objects y errores de negocio. Python puro, sin logs.        |
| `application/`    | Casos de uso que dependen solo de puertos; identificador de correlación.     |
| `infrastructure/` | Adaptadores: API FastAPI, logs JSON, MongoDB y el consumidor RabbitMQ.       |

Dos pruebas de arquitectura (`tests/unit/architecture/`) hacen cumplir los límites:

- **`test_domain_purity.py`:** el dominio solo importa la librería estándar y a sí mismo, sin
  `logging` ni imports relativos.
- **`test_infrastructure_boundary.py`:** ni `domain` ni `application` importan el driver de
  MongoDB (`pymongo`, `motor`, `bson`), los clientes de RabbitMQ (`aio_pika`, `aiormq`, `pamqp`,
  `pika`) ni el framework web (`fastapi`, `starlette`, `pydantic`, `uvicorn`).

## API y observabilidad

```bash
make audit-api   # desde la raíz: http://localhost:8001/docs
```

Sin `make`, desde esta carpeta:
`uv run --env-file ../../.env uvicorn audit_catalog.infrastructure.api.app:create_app --factory --port 8001`.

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
- Cada petición registra `http.request.started` y `http.request.completed` y devuelve
  `X-Request-ID` (se acepta el del cliente si es seguro).

## Consumidor de eventos

```bash
make consume   # desde la raíz; sin make, desde esta carpeta:
uv run --env-file ../../.env audit-catalog-consumer
```

Es un proceso aparte de la API. Lee la cola durable `audit-catalog.events`, enlazada a
`orders-inventory.#` en el exchange `orderflow.events`, y guarda cada evento en la colección
`events` de MongoDB. Recibe todos los tipos que publica orders-inventory y no solo algunos: el relay
publica con `mandatory` y se detiene en el primer evento que no llega a ninguna cola.

| Situación | Qué hace |
|-----------|----------|
| Evento nuevo | Lo inserta, confirmado en el journal de MongoDB, y recién entonces hace el ack. |
| `event_id` repetido | El índice único rechaza la inserción; se registra como duplicado y se hace el ack. |
| Cuerpo malformado, tipo desconocido o documento que MongoDB no admite | Pasa directo a `audit-catalog.events.dead`, sin reintentos, con un log `ERROR`. No bloquea a los siguientes ni se pierde. |
| MongoDB cae en marcha | Reintenta cada mensaje con espera creciente; si agota los reintentos, pasa a `.dead` con la causa. |
| MongoDB caído al arrancar | No consume nada: los mensajes esperan en la cola, sin gastar reintentos. |
| RabbitMQ caído, o la cola fue borrada | Reconecta y vuelve a declarar la cola. |

Las reconexiones esperan 1 segundo, luego 2, 4 y así hasta 30, al arrancar y en marcha; al lograr
conectar, la espera vuelve a 1. La cola se declara antes de tocar MongoDB, así que los eventos se
acumulan en ella aunque la base esté caída. Si se corta la conexión entre guardar y hacer el ack,
RabbitMQ vuelve a entregar el mensaje y el índice único evita el segundo registro.

Cada documento guarda el sobre del evento (`event_id`, `event_type`, `event_version`,
`aggregate_id`, `occurred_at`, `payload`), su `correlation_id`, `recorded_at` y `order_id`, que es
`null` en los eventos de producto (`StockAdjusted`, `ProductPriceChanged`). MongoDB guarda los
instantes con precisión de milisegundos.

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
  registrados antes que él. `occurred_at` no basta para reconstruir el orden: al cancelar una orden
  pagada, `OrderCancelled` y `RefundRequested` pueden tener el mismo instante. El orden exacto es el
  de `outbox.position` en orders-inventory, que todavía no viaja en el mensaje; la línea de tiempo
  de auditoría la necesita.
- **Causa en `.dead`:** headers `x-audit-dead-reason` (`retries_exhausted` o `unprocessable`),
  `x-audit-dead-error-type`, `x-audit-dead-error` y `x-audit-dead-retries`.
- **Cambiar las esperas** no choca con las colas existentes, porque la espera va en el nombre. Las
  colas de reintento que dejan de usarse se vacían solas al vencer y luego se pueden borrar.
- **La cola `audit-catalog.events` no cambió**, así que no hay que recrearla. Si algún día cambian
  sus argumentos, RabbitMQ rechaza la declaración (`PRECONDITION_FAILED`) hasta borrarla.
  Para recrearla sin perder eventos: detener el relay de orders-inventory, que conserva los nuevos en
  su outbox; dejar corriendo el consumidor anterior hasta que `audit-catalog.events` y las
  `.retry.<ms>` queden vacías; detenerlo, borrar la cola, arrancar el consumidor nuevo y después el
  relay.
- **`.dead` mezcla dos casos:** los que se pueden recuperar (`retries_exhausted`) y los que no
  (`unprocessable`). Al devolverlos se mueven todos; los segundos regresan a `.dead` una sola vez,
  con otro log `ERROR`.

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
   uv run --env-file ../../.env uvicorn audit_catalog.infrastructure.api.app:create_app --factory --port 8001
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

## Calidad

Mismos gates que orders-inventory, en local (`make lint`, `make test`) y en el CI: Ruff (lint y
formato), mypy `strict`, pytest con cobertura del 100% de líneas y ramas y mutation testing del
dominio (`make mutation`).

`tests/integration/test_consumer.py` corre el consumidor contra MongoDB y RabbitMQ reales a través
de un proxy TCP que corta y restablece cada servicio, al arrancar y en marcha.
