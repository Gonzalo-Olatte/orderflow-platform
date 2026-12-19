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

## Base de datos y migraciones

El modelo relacional vive en `infrastructure/persistence/models.py` (SQLAlchemy 2, estilo
declarativo tipado) y las migraciones en `infrastructure/persistence/migrations/` (Alembic). El
dominio no conoce estas clases: los repositorios traducen entre filas y agregados.

```bash
make up        # PostgreSQL local con docker compose (desde la raíz)
make migrate   # migraciones y tenant por defecto en la base de .env
```

La conexión se arma con `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`,
`POSTGRES_DB` y, opcional, `POSTGRES_SSLMODE`: las mismas variables sirven para la base local o
para una base administrada en la nube. Volver a aplicar `make migrate` no cambia nada si la base
ya está al día. Sin `make`, o para revertir, desde esta carpeta:

```bash
uv run --env-file ../../.env alembic upgrade head     # make migrate, paso 1: esquema
uv run --env-file ../../.env orders-inventory-tenant  # make migrate, paso 2: tenant, repetible
uv run --env-file ../../.env alembic downgrade base   # borra todas las tablas
uv run --env-file ../../.env orders-inventory-seed    # make seed: productos de ejemplo, repetible
```

| Tabla              | Contenido                                                                     |
|--------------------|-------------------------------------------------------------------------------|
| `tenants`          | Moneda (fija) y políticas de venta de cada tenant.                            |
| `products`         | SKU, nombre, precio, existencias y reservas (CHECK `reserved <= on_hand`).    |
| `orders`           | Estado, `pay_until`, referencia de pago, courier y seguimiento, `retract_until` y motivo de cancelación. |
| `order_lines`      | Líneas en orden (`position`), un SKU por orden, precio unitario congelado.    |
| `carts`            | Estado, vencimiento y la orden que generó al comprarse.                       |
| `cart_items`       | Ítems en orden, con el precio y la moneda que vio el cliente.                 |
| `payments`         | Cada confirmación de pago recibida; `payment_ref` única evita aplicarla dos veces. |
| `payment_transactions` | Transacciones creadas en la pasarela; las `OPEN` son las que se concilian. |
| `simulated_webpay_transactions` | Estado de la pasarela simulada; la tienda no la lee.             |
| `idempotency_keys` | `Idempotency-Key` única, SHA-256 del cuerpo y respuesta guardada.             |
| `outbox`           | Eventos de dominio por publicar, en orden (`position`), con `correlation_id`. |

Importes en `NUMERIC(19, 4)` con su moneda, instantes en `TIMESTAMPTZ` y estados como texto con
CHECK. Las restricciones siguen una convención de nombres (`pk_`, `fk_`, `uq_`, `ck_`, `ix_`)
para que el código pueda reconocer, por ejemplo, una clave de idempotencia repetida.

Las pruebas de `tests/integration/test_migrations.py` crean una base temporal propia: aplican la
migración, comprueban que el esquema coincide con el modelo, la revierten y la vuelven a aplicar.

## Repositorios y unidad de trabajo

Los casos de uso hablan con los puertos de `application/ports.py`; `SqlAlchemyUnitOfWork`
(`infrastructure/persistence/unit_of_work.py`) los implementa con una transacción de PostgreSQL
por caso de uso:

```python
with SqlAlchemyUnitOfWork(create_database_engine()) as uow:
    products = uow.products.get_many_for_update(skus)  # bloquea, ordenados por SKU
    order = place_order(order_id, items, products, now, policy)
    uow.orders.add(order)
    uow.commit()  # guarda lo que cambió y deja los eventos en el outbox, todo junto
```

- **Bloqueo antes de modificar:** `get` no bloquea; para cambiar un agregado se lee con
  `get_for_update` (productos, órdenes y carritos) o `get_many_for_update`, que bloquea todos los
  productos en una sola consulta ordenada por SKU para evitar interbloqueos. Guardar un agregado
  modificado que se leyó sin bloqueo, o bloquear uno ya leído sin bloqueo, es un error
  (`PersistenceUsageError`): así nunca se pisa el cambio de otra transacción.
- **Solo lo que cambió:** cada agregado se compara al confirmar con la foto tomada al cargarlo;
  un agregado solo leído no se escribe. Dentro de una unidad de trabajo, el mismo agregado es
  siempre la misma instancia.
- **Outbox transaccional:** `commit` retira los eventos con `pull_events()` y los inserta en
  `outbox` en la misma transacción que el cambio, con `correlation_id` (el `X-Request-ID` de la
  petición). Se garantiza el orden de los eventos de un mismo agregado; entre agregados
  distintos el orden no indica cuál ocurrió primero. El relay los publica (ver
  [Publicar los eventos](#publicar-los-eventos-relay-del-outbox)).
- **Salir sin `commit`** (con o sin excepción) revierte la transacción y libera los bloqueos.
  Después de un `commit` los bloqueos ya se liberaron: lo que se quiera volver a modificar se
  lee y bloquea otra vez.
- **Contrato compartido:** `tests/contracts/unit_of_work_contract.py` corre los mismos casos
  contra el fake en memoria (pruebas unitarias) y contra PostgreSQL real (integración), más una
  prueba de dos compradores simultáneos por la última unidad: solo uno la reserva.
- **Clave duplicada:** agregar un agregado cuya clave ya está guardada (por ejemplo, dos altas
  simultáneas del mismo SKU) falla en `commit` con `DuplicateAggregateError` y no se guarda
  nada; el caso de uso lo traduce a su error de dominio.

## Casos de uso de productos y stock

`application/use_cases/products.py` reúne el catálogo y el stock. Cada caso de uso abre su
unidad de trabajo, recibe datos primitivos y devuelve un `ProductView` (SKU, nombre, precio,
moneda y existencias), así la API no conoce los agregados:

| Caso de uso      | Qué hace                                                   | Eventos al outbox     |
|------------------|------------------------------------------------------------|-----------------------|
| `create_product` | Alta con stock inicial opcional, en la moneda del tenant; un SKU repetido da `ProductAlreadyExistsError`. | `StockAdjusted` si hay stock inicial |
| `adjust_stock`   | Ingreso (`change` > 0) o retiro (< 0) con el producto bloqueado; nunca retira lo reservado. | `StockAdjusted` |
| `change_price`   | Precio nuevo en la moneda del producto; repetir el precio no hace nada. | `ProductPriceChanged` (precio y moneda anteriores y nuevos) |
| `get_product`, `list_products` | Consultas sin bloqueo, ordenadas por SKU. | — |

### Una sola moneda por tenant

Cada tenant (la tienda) vende en una sola moneda, que se elige al crearlo y no se puede cambiar
después, y un producto nunca cambia de moneda. Los precios se muestran en esa misma moneda: no hay
conversión. La regla se exige en cada lugar donde podría romperse, con `CurrencyMismatchError`
(422) y sin cambiar nada:

| Dónde | Qué impide |
|---|---|
| `Tenant` | Es inmutable, y la API de políticas no acepta una moneda. |
| `tenants_currency_is_fixed` | Cambiar la moneda con un `UPDATE` directo: lo rechaza un trigger de PostgreSQL. |
| `Tenant.require_currency_of_catalog` | Crear el tenant en otra moneda si ya hay productos guardados. |
| `Product.create(tenant, ...)` | Dar de alta un producto en una moneda que no es la del tenant. |
| `Product.change_price` | Pasar un producto a otra moneda. |
| `Cart.add_item` y `Cart.accept_price` | Que un producto ya agregado cambie de moneda dentro del carrito. |

Un carrito o una orden con productos de dos monedas también se rechaza (422), con
`InvalidCartError` o `InvalidOrderError`.

Una base anterior a esta regla podría tener ya productos en dos monedas: hay que corregirla a mano,
porque el tenant no se puede crear con ninguna. Se revisa con
`SELECT currency, count(*) FROM products GROUP BY currency`.

Los productos de ejemplo de `make seed` están en CLP: en una tienda con otra moneda no carga
ninguno y lo avisa (si ya estaban cargados, solo informa que existen). El constructor de `Product`
no comprueba la moneda del tenant, para que todo producto guardado se pueda leer.

Las pruebas (`tests/unit/application/test_product_use_cases.py`) usan la unidad de trabajo en
memoria, que cumple el mismo contrato que la de PostgreSQL.

## Tenant y sus políticas

El tenant se guarda en la tabla `tenants` con su moneda y sus políticas de venta. Lo crea
`orders-inventory-tenant`, que `make migrate` corre después de las migraciones: es repetible y, si
el tenant ya existe, no cambia nada. Mientras no exista, la API responde 503 a todo lo que necesite
sus políticas (carritos, crear una orden, despachar, entregar y dar de alta productos) y el seed no
carga nada.

| Ruta | Qué hace |
|---|---|
| `GET /tenants/{id}` | Moneda, políticas y `effective_max_order_lines`, el máximo que rige. |
| `PUT /tenants/{id}/policies` | Reemplaza todas las políticas. Todos los campos son obligatorios; uno desconocido, como `currency`, da 422. |

| Política | Por defecto | Admite | Valor inicial |
|---|---|---|---|
| `timezone` | `UTC` | Zona IANA; cuenta el retracto y es la del panel (`America/Santiago` en Chile) | `ORDER_LEGAL_TIMEZONE` |
| `locale` | `es-CL` | Idioma y país (`es-CL`, `en-US`); formato de montos y fechas en el panel | — |
| `payment_window_minutes` | 20 | 1 a 43200 (30 días); minutos con el stock reservado esperando el pago | `ORDER_PAYMENT_WINDOW_MINUTES` |
| `retract_days` | 10 | 1 a 365; días corridos desde la entrega | `ORDER_RETRACT_DAYS` |
| `cart_ttl_minutes` | 120 | 1 a 43200; vigencia del carrito desde su último cambio | `CART_TTL_MINUTES` |
| `max_order_lines` | `null` | `null` (sin máximo propio: rige el tope de la plataforma) o 1 a 150 | — |
| `couriers` | `[]` | Hasta 20 nombres con los que se puede despachar; vacía admite cualquiera | — |
| `low_stock_threshold` | 5 | 0 a 10000; desde cuántas unidades el panel avisa que quedan pocas | — |

- **Las variables de entorno son solo los valores iniciales.** Se leen una vez, al crear el tenant,
  junto con `TENANT_CURRENCY` (CLP si falta). Un valor inválido impide crearlo, con el motivo.
- **Un cambio rige desde la petición siguiente**, en todas las instancias de la API y sin reiniciar:
  las políticas se leen de la base en cada petición y no se guardan en memoria.
- **Lo ya creado conserva su plazo.** `pay_until`, `retract_until` y el vencimiento del carrito se
  guardan al fijarlos; el del carrito se vuelve a calcular con su próximo cambio.
- **Bajar `max_order_lines`** no toca las órdenes existentes. Un carrito que ya lo supera se puede
  ver y reducir, pero no comprar (422) hasta que cumpla el máximo.
- **El tope de 150 no se puede superar:** lo comprueban el dominio y un CHECK de PostgreSQL.
- **Sin PostgreSQL** la petición falla: nunca se vende con políticas supuestas.

La plataforma todavía no identifica al tenant de una petición, así que se vende siempre con
`default`. Lo resuelve una sola dependencia (`current_tenant` en
`infrastructure/api/dependencies.py`). Tampoco hay roles: hasta que existan, quien llega a la API
puede cambiar las políticas, igual que los precios y el stock.

**Actualizar una instalación anterior:** correr `make migrate`. Crea el tenant con los valores que
tenga `.env` en ese momento, los mismos con los que se venía vendiendo. Si alguno supera los máximos
de la tabla, que antes no existían, el comando lo indica y hay que ajustarlo para crear el tenant.

### Cómo verificar las políticas

En PowerShell, desde la raíz del repositorio, con `.env` copiado de `.env.example`.

**Terminal 1**, la API en el puerto 8000:

```powershell
docker compose up -d --wait postgres
cd backend/orders-inventory
uv run --env-file ../../.env alembic upgrade head
uv run --env-file ../../.env orders-inventory-tenant
uv run --env-file ../../.env orders-inventory-seed
uv run --env-file ../../.env uvicorn orders_inventory.infrastructure.api.app:create_app --factory
```

**Terminal 2**, funciones para cambiar políticas, comprar y ver el motivo de un rechazo:

```powershell
$tenant = "http://localhost:8000/tenants/default"
function Set-Policy($changes) {
    $policies = (Invoke-RestMethod $tenant).policies
    foreach ($name in $changes.Keys) { $policies.$name = $changes[$name] }
    Invoke-RestMethod "$tenant/policies" -Method Put -ContentType "application/json" -Body ($policies | ConvertTo-Json)
}
function Buy($skus) {
    $items = @($skus | ForEach-Object { @{ sku = $_; quantity = 1 } })
    $body = @{ items = $items } | ConvertTo-Json -Depth 3
    $key = @{ "Idempotency-Key" = [guid]::NewGuid().ToString() }
    Invoke-RestMethod "http://localhost:8000/orders" -Method Post -ContentType "application/json" -Headers $key -Body $body
}
function Show-Error([scriptblock]$call) {
    try { & $call } catch {
        $stream = $_.Exception.Response.GetResponseStream()
        $stream.Position = 0
        $reader = New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8)
        "$([int]$_.Exception.Response.StatusCode) $($reader.ReadToEnd())"
    }
}
```

1. **Máximo de líneas.** Con un máximo de 1, la orden de dos productos responde 422 ("La orden
   admite hasta 1 líneas: tiene 2"); sin máximo propio rige 150 y se crea.

   ```powershell
   (Set-Policy @{ max_order_lines = 1 }).effective_max_order_lines
   Show-Error { Buy "MUG-003", "TSH-001" }
   (Set-Policy @{ max_order_lines = $null }).effective_max_order_lines
   (Buy "MUG-003", "TSH-001").status
   ```

2. **Tope de la plataforma y moneda.** Los dos cambios responden 422 y no cambian nada.

   ```powershell
   Show-Error { Set-Policy @{ max_order_lines = 151 } }
   $withCurrency = (Invoke-RestMethod $tenant).policies | Select-Object *, @{ Name = "currency"; Expression = { "USD" } }
   Show-Error { Invoke-RestMethod "$tenant/policies" -Method Put -ContentType "application/json" -Body ($withCurrency | ConvertTo-Json) }
   (Invoke-RestMethod $tenant).currency
   ```

3. **La base también protege la moneda:** el trigger rechaza el cambio directo.

   ```powershell
   docker compose exec postgres psql -U orderflow -d orders_inventory -c "UPDATE tenants SET currency = 'USD'"
   ```

## Crear una orden (reserva bloqueante)

`application/use_cases/orders.py` · `create_order(uow, CreateOrder(idempotency_key, items=[OrderItem(sku, quantity), ...]), policy)`:

1. Bloquea **todos** los productos de la orden en una sola consulta
   `SELECT ... WHERE sku IN (...) ORDER BY sku COLLATE "C" FOR NO KEY UPDATE`. Dos órdenes con los
   mismos SKU los bloquean siempre en el mismo orden, aunque el cliente los liste distinto, así que
   no se interbloquean. `FOR NO KEY UPDATE` es exclusivo entre quienes mueven stock, pero compatible
   con la clave foránea de `cart_items`: un carrito que se guarda con esos productos, en cualquier
   orden, no espera a la orden ni la hace esperar (`tests/integration/test_cart_order_locks.py`).
2. Con las filas bloqueadas vuelve a validar: el precio de cada línea es el **actual** del
   producto (aunque el cliente haya visto otro, por ejemplo en el carrito) y el stock disponible
   descuenta lo ya reservado.
3. Si alguna línea no tiene stock, lanza `InsufficientStockError` (409 en la API de la 2.7) y no
   reserva nada. Si todas alcanzan, la orden nace en `PENDING_PAYMENT` con
   `pay_until = ahora + payment_window`, reserva el stock y deja `OrderCreated` en el outbox, todo
   en el mismo commit.

La `OrderPolicy` sale de las políticas del tenant (`TenantPolicies.order_policy`, ver
[Tenant y sus políticas](#tenant-y-sus-políticas)). Las pruebas de integración
(`tests/integration/test_create_order.py`) lanzan compradores simultáneos contra PostgreSQL real:
de seis por la última unidad solo uno la reserva, y ocho órdenes con los mismos SKU en orden
inverso terminan todas sin interbloquearse.

## Idempotency-Key (sin órdenes duplicadas)

Cada creación lleva una clave del cliente (`CreateOrder.idempotency_key`; la API de la 2.7 la
toma del header `Idempotency-Key`). Debe tener de 1 a 255 caracteres ASCII visibles, sin espacios;
si no, `InvalidIdempotencyKeyError`.

- **Misma clave y mismo cuerpo:** devuelve la misma orden con su estado actual (pendiente con el
  tiempo que le queda, pagada, cancelada…) y el header `Idempotent-Replayed: true`, sin bloquear
  productos ni crear otra orden. Sirve para reintentar sin miedo cuando se cortó la red, y el
  cliente nunca ve como pendiente una orden que ya no lo está. Responde 201 como la primera vez: el
  header distingue el reintento de una orden nueva.
- **Misma clave con otro cuerpo:** `IdempotencyKeyReusedError` (422 en la 2.7) y nada cambia. El
  cuerpo se compara por su SHA-256 canónico: el orden de los campos no importa, el de las líneas sí.
- **Un intento que falló** (por ejemplo, sin stock) no guarda la clave: repetirlo lo vuelve a intentar.

La clave se guarda en `idempotency_keys` con el hash, el estado (201) y la respuesta en JSONB, en el
mismo commit que la orden, su reserva y `OrderCreated`. Antes de bloquear productos,
`claim(key)` toma `pg_advisory_xact_lock` sobre la clave: los reintentos simultáneos de la misma
petición esperan al primero y luego leen su respuesta (con READ COMMITTED cada sentencia ve lo ya
confirmado), en vez de competir por el stock. La clave primaria de la tabla es el respaldo final:
si aun así llegara un duplicado, el commit falla con `DuplicateAggregateError` y el caso de uso
responde con la orden de la otra petición, como en un reintento.

## Cancelar una orden

`application/use_cases/orders.py` · `cancel_order(uow, CancelOrder(order_id, reason))`, con motivo
`CUSTOMER` o `STORE`:

1. Bloquea **primero la orden** (`SELECT ... FOR UPDATE`) y después sus productos, en orden de SKU.
   Dos cancelaciones simultáneas de la misma orden se serializan en la fila de la orden: la
   segunda ya la ve cancelada y no libera nada.
2. Desde `PENDING_PAYMENT` o `AWAITING_DISPATCH` la orden pasa a `CANCELLED`, libera su reserva y
   deja `OrderCancelled` en el outbox; si estaba pagada, también `RefundRequested`.
3. En cualquier otro estado, también si ya estaba cancelada, lanza `InvalidOrderTransitionError`
   (409 en la 2.7) sin cambios. Una orden inexistente lanza `OrderNotFoundError` y un motivo
   distinto de `CUSTOMER`/`STORE`, `InvalidOrderError`.

`tests/integration/test_cancel_order.py` lanza seis cancelaciones a la vez contra PostgreSQL real
mientras otra orden reserva el mismo SKU: solo una cancela y la reserva de la otra orden queda intacta.

## Publicar los eventos (relay del outbox)

```bash
make relay                                                 # desde la raíz
uv run --env-file ../../.env orders-inventory-relay        # lo mismo, desde esta carpeta
```

Es un proceso aparte de la API. Cada pasada lee los eventos pendientes en orden de `position`, los
publica en el exchange `orderflow.events` y marca cada uno solo cuando RabbitMQ confirmó que quedó
en una cola. La entrega es *al menos una vez*: el consumidor descarta repetidos por `event_id`.

El cuerpo del mensaje lleva `event_id`, `event_type`, `event_version`, `aggregate_id`,
`occurred_at`, `position` y `payload`. `position` es la del outbox: los eventos de una orden se
guardan con la orden bloqueada, así que su `position` sigue el orden en que ocurrieron, aun cuando
`occurred_at` empata (al cancelar una orden pagada, `OrderCancelled` y `RefundRequested` pueden
quedar con el mismo instante). audit-catalog ordena con ella la línea de tiempo de cada orden. Al
desplegar, el consumidor de audit-catalog va antes que este relay (ver su README).

| Falla                                   | Qué hace el relay                                        |
|-----------------------------------------|----------------------------------------------------------|
| RabbitMQ no responde, o ninguna cola está enlazada | `outbox.event.publish_failed`; el evento queda pendiente y se reintenta. |
| PostgreSQL no responde o corta la conexión | `outbox.relay.database_unavailable`; reintenta en la pasada siguiente. |
| PostgreSQL cae después de publicar y antes de marcar | El evento se vuelve a publicar con el mismo `event_id`. |

`OUTBOX_RELAY_INTERVAL_SECONDS` (1 por defecto) es la espera entre pasadas cuando no queda nada por
publicar o algo falló. Debe ser mayor que cero y a lo más 86400; si no, el proceso no arranca. La
conexión con RabbitMQ no usa latidos: puede pasar horas en reposo sin que el broker la corte.

## Vencer las órdenes impagas (job)

```bash
make expire                                                # desde la raíz
uv run --env-file ../../.env orders-inventory-expirer      # lo mismo, desde esta carpeta
```

Cada pasada toma las órdenes `PENDING_PAYMENT` con `pay_until` cumplido (`FOR UPDATE SKIP LOCKED`),
las cancela con motivo `PAYMENT_EXPIRED`, libera su reserva y deja `OrderCancelled` en el outbox,
todo en una transacción. Se pueden correr varios procesos a la vez: ninguno repite una orden. Si
PostgreSQL no responde registra `orders.expiration.database_unavailable` y reintenta en la pasada
siguiente.

| Variable                            | Por defecto | Uso                                             |
|-------------------------------------|-------------|-------------------------------------------------|
| `ORDER_EXPIRATION_INTERVAL_SECONDS` | `30`        | Espera entre pasadas; a lo más 86400 (un día).  |
| `ORDER_EXPIRATION_BATCH_SIZE`       | `100`       | Órdenes por pasada; a lo más 10000.             |

## Conciliar los pagos (job)

```bash
make reconcile                                             # desde la raíz
uv run --env-file ../../.env orders-inventory-reconciler   # lo mismo, desde esta carpeta
```

Si la pasarela cobra y la tienda falla justo después (se cae la base o el proceso), el cobro queda
sin registrar y su transacción sigue `OPEN`. Cada pasada pregunta a la pasarela por todas las
transacciones `OPEN`:

| La pasarela responde             | Qué hace la pasada                                              |
|----------------------------------|-----------------------------------------------------------------|
| Confirmada (cobrada o rechazada) | Registra el pago con las mismas reglas que `POST /orders/{id}/payment`. |
| Vencida sin cobrarse             | Cierra la transacción (`ABANDONED`); la orden no cambia.        |
| Todavía se puede confirmar       | Nada: conciliar nunca cobra.                                    |

El pago cuenta desde que la tienda lo registra: si para entonces el plazo de la orden venció, se
pide su devolución (`LATE_PAYMENT`). Se pueden correr varios procesos a la vez, y a la vez que la
API: cada cobro se registra una sola vez.

| Falla                                              | Qué hace el proceso                           |
|----------------------------------------------------|-----------------------------------------------|
| La pasarela no responde, o responde por otra orden | Deja `payments.reconciliation.failed` con la orden, sigue con las demás y reintenta en la pasada siguiente. |
| PostgreSQL no responde o corta la conexión         | Corta la pasada, deja `payments.reconciliation.database_unavailable` y reintenta en la siguiente. |

Bajar la migración 0003 borra las transacciones: antes hay que correr la conciliación hasta que
`registered_count` sea 0, o un cobro sin registrar se pierde.

`PAYMENT_RECONCILIATION_INTERVAL_SECONDS` (60 por defecto, a lo más 86400) es la espera entre
pasadas.

`tests/integration/test_payment_reconciliation.py` pierde el registro de un cobro al confirmar la
transacción y comprueba que la pasada siguiente lo registra una vez: con cuatro conciliaciones a la
vez, compitiendo con el cliente y con PostgreSQL, la pasarela o RabbitMQ caídos.

## API y logs estructurados

```bash
make api        # desde la raíz; documentación en http://localhost:8000/docs
uv run --env-file ../../.env uvicorn orders_inventory.infrastructure.api.app:create_app --factory
curl -i http://localhost:8000/health
```

Toda petición que no se puede cumplir responde con el mismo cuerpo, `{"error", "detail"}`: las
reglas del negocio (400, 404, 409, 410 o 422), un cuerpo con forma incorrecta (422
`InvalidRequestError`, con el campo y el motivo), un JSON ilegible y una ruta que no existe. El
mensaje de un error de forma no repite el valor recibido.

Límites, para que nada que se acepte deje de caber en la base:

| Dato                                  | Límite                                                      |
|---------------------------------------|-------------------------------------------------------------|
| Cantidades y stock                    | Hasta 2147483647, también como resultado de una suma.       |
| Importes                              | Menores que 10^15, también el subtotal y el total. Una orden cuyo total no cabe se rechaza al crearla, antes de cualquier pago. |
| Líneas de una orden y productos de un carrito | El máximo del tenant (`max_order_lines`), hasta 150 (`PLATFORM_MAX_ORDER_LINES`), tope de la plataforma. |
| Nombre, courier y número de seguimiento | Sin caracteres de control ni Unicode inválido.            |

`tests/integration/test_hostile_input.py` recorre cada campo del cuerpo y de la ruta con valores
fuera de esos límites, `NaN`, infinitos y NUL: ninguno provoca un 500.

Todos los logs salen a la salida estándar en JSON, un objeto por línea, con `timestamp` (UTC),
`level`, `logger`, `message` y `request_id`. El nivel mínimo se elige con `LOG_LEVEL` (`INFO` por
defecto; un valor desconocido detiene el arranque). Las líneas se escriben siempre en UTF-8, también
en Windows cuando la salida se redirige a un archivo o tubería (`make api > api.log`), donde Python
usaría cp1252 y dejaría las tildes ilegibles.

En Windows PowerShell 5.1, `>` vuelve a codificar la salida con la página de códigos de la consola.
Antes de redirigir, ejecutar `[Console]::OutputEncoding = [Text.Encoding]::UTF8`, o redirigir con
`cmd /c "... > api.log"`, que guarda los bytes tal cual.

- **Peticiones HTTP** (`orders_inventory.http`): `http.request.started` con `method` y `path`, y
  `http.request.completed` con además `status_code` y `duration_ms`. La ruta va sin query string
  y nunca se registran cabeceras ni cuerpos. Un error no controlado responde 500 y se registra
  con nivel `ERROR` y su traza.
- **`X-Request-ID`:** se reutiliza el del cliente si tiene de 1 a 128 caracteres
  `A-Z a-z 0-9 . _ : -`; si no, se genera uno. Siempre vuelve en la respuesta y acompaña a todos
  los logs de esa petición (vive en `application/correlation.py`, listo para propagarse como
  `correlation_id` al publicar eventos).
- **Casos de uso** (`orders_inventory.use_cases`): cada caso de uso se decora con
  `@logged_use_case("nombre")`, que registra `use_case.invoked` y luego `use_case.succeeded`
  o `use_case.failed` con `outcome` (`domain_error` como `WARNING`, `unexpected_error` como
  `ERROR`), `error_type` y `duration_ms`. Los argumentos nunca se registran.
- El dominio no registra logs; el test de arquitectura prohíbe importar `logging` en `domain/`.

```json
{"timestamp": "2026-12-09T18:40:12.345+00:00", "level": "INFO", "logger": "orders_inventory.http", "message": "http.request.completed", "request_id": "3f9c0a1e5b7d4c2a9e8f6d1b0c3a5e7f", "method": "GET", "path": "/health", "status_code": 200, "duration_ms": 1.274}
```

## Carrito

El carrito (`Cart`) es el paso previo a la orden y **no reserva stock**: la reserva ocurre al
crear la orden. Está `ACTIVE` hasta que se compra (`CHECKED_OUT`, guarda la orden que generó) o
vence (`EXPIRED`). Dura 2 horas desde el último cambio del cliente, salvo que el tenant
defina otra vigencia (`cart_ttl_minutes`).

Cada ítem guarda el precio que vio el cliente. `checkout_cart` es todo o nada y sigue este orden:

1. Exige un carrito activo, vigente y con ítems.
2. Si algún precio cambió, lanza `CartPriceChangedError` con los cambios y no toca nada; el
   cliente acepta el precio nuevo (`accept_price`) y vuelve a intentar. El precio nuevo está
   siempre en la misma moneda: un producto nunca la cambia.
3. Crea la orden y reserva el stock de todas las líneas (`place_order`).
4. Marca el carrito como comprado, previa comprobación de que la orden tiene exactamente sus
   ítems, cantidades y precios; así no se puede comprar dos veces ni con precios desactualizados.

Un carrito vencido responde siempre `CartExpiredError`, tanto si sigue `ACTIVE` con el plazo
cumplido como si ya se cerró como `EXPIRED`.

### Tiempo restante (`seconds_left`)

Toda respuesta con un carrito o una orden trae `seconds_left`: los segundos enteros que faltan
para que venza el carrito (`null` si ya se compró) o el plazo de pago de la orden (`null` si ya no
está en `PENDING_PAYMENT`), calculados al responder y nunca negativos. También el reintento con
la misma `Idempotency-Key`, que responde con el estado actual de la orden. Es la única fuente de
la cuenta regresiva: la conexión en vivo no la envía. El panel cuenta hacia atrás desde ahí con un
reloj monótono y, al recargar o volver a la pestaña, lo vuelve a pedir: la hora del equipo del
cliente no interviene. El vencimiento real lo sigue decidiendo el
servidor (carrito vencido: 410; orden impaga: el job de vencimiento).

## Ciclo de vida de la orden

Pensado para una tienda online en Chile. Los plazos viven en `OrderPolicy` (configurable por
tenant) y el instante actual llega como parámetro, siempre con zona horaria.

| Estado              | Significado                                  | Stock                |
|---------------------|----------------------------------------------|----------------------|
| `PENDING_PAYMENT`   | Creada; espera el pago (20 minutos)          | Reservado            |
| `AWAITING_DISPATCH` | Pagada; espera el despacho                   | Reservado            |
| `IN_DISPATCH`       | Entregada al courier                         | Descontado           |
| `DELIVERED`         | Recibida; corre el plazo de retracto         | Descontado           |
| `RETURNED`          | Devuelta por derecho a retracto              | Reingresado          |
| `CANCELLED`         | Pago rechazado o vencido, cliente o tienda   | Liberado             |

- **Pago:** se acepta mientras la orden espera el pago, antes de `pay_until` y si lo cobrado es
  exactamente su total. Si no, pide devolver lo cobrado (`RefundRequested`) con el motivo de por qué
  no se aplicó: `AMOUNT_MISMATCH` si se cobró otro monto u otra moneda (la orden sigue pendiente y
  se puede volver a pagar dentro del plazo), `DUPLICATE_PAYMENT` si la
  orden ya tenía otro pago, `ORDER_CANCELLED` si el cliente, la tienda o un pago rechazado ya la
  habían cancelado (a cualquier hora) y `LATE_PAYMENT` si se venció el plazo de pago. Repetir la
  confirmación del pago ya aplicado no hace nada; descartar reintentos de un pago devuelto le
  corresponde a la capa de aplicación (por referencia de pago).
- **Cancelación:** desde `PENDING_PAYMENT` o `AWAITING_DISPATCH`; si la orden estaba pagada,
  también pide el reembolso.
- **Retracto:** 10 días corridos por defecto (Ley 19.496, art. 3 bis), contados como los plazos
  legales chilenos (Código Civil, arts. 48 y 50): desde el día siguiente a la entrega, según la
  fecha local, hasta la medianoche del último día. `OrderPolicy` define los días (por ejemplo 90
  cuando no se envió la confirmación escrita del art. 12 A) y la zona horaria legal del tenant;
  para empresas chilenas es `America/Santiago`, incluidos sus cambios de horario. El retracto se
  acepta mientras `now < retract_until`, que se guarda en UTC.

### Rutas del ciclo de vida y pasarela simulada

| Ruta                               | Qué hace                                                       |
|------------------------------------|----------------------------------------------------------------|
| `POST /orders/{id}/payment-transactions` | Crea la transacción por el total de la orden: `token`, `url`, `amount`, `currency` y `expires_at`; 409 si no espera pago |
| `POST /simulated-webpay/payments`  | `{"token", "approve"}`: el cliente aprueba o rechaza en la pasarela simulada |
| `POST /orders/{id}/payment`        | `{"token"}`: confirma la transacción, comprueba el monto y lo aplica |
| `POST /orders/{id}/dispatch`       | `{"courier", "tracking_number"}`: pasa a `IN_DISPATCH`; 422 si el tenant no usa ese courier |
| `POST /orders/{id}/deliver`        | Pasa a `DELIVERED` y fija `retract_until` según `OrderPolicy`  |
| `POST /orders/{id}/retract`        | Retracto dentro del plazo (`RETURNED`); fuera de plazo, 409    |

El pago pasa por el puerto `PaymentGateway` (`application/ports.py`), con los pasos de Webpay:
*create*, *commit* y *status*. En desarrollo lo implementa `SimulatedWebpay`
(`infrastructure/payments.py`):

```mermaid
sequenceDiagram
    actor C as Cliente
    participant T as orders-inventory
    participant P as Pasarela simulada
    C->>T: POST /orders/{id}/payment-transactions
    T->>P: create(orden, total)
    P-->>T: token, url, vencimiento
    T->>T: guarda la transacción (OPEN)
    T-->>C: token, url, monto
    C->>P: POST /simulated-webpay/payments (aprueba)
    C->>T: POST /orders/{id}/payment (token)
    T->>P: commit(token): aquí se cobra
    P-->>T: referencia, orden y monto cobrado
    T->>T: compara el monto con el total y registra el pago
    T-->>C: ACCEPTED, REJECTED o REFUND_REQUESTED
```

La simulación guarda su estado en `simulated_webpay_transactions` con transacciones propias, como
si fuera la base de otra empresa: un cobro queda hecho aunque la tienda falle al registrarlo. Una
transacción sin confirmar vence en una hora y desde entonces no se puede cobrar; es un plazo de la
simulación, no de Webpay. Con `charged_amount` en `POST /simulated-webpay/payments` la pasarela
cobra otro monto, para ver cómo lo detecta la tienda. Es solo para desarrollo y demostración: quien
tenga el token puede aprobar el pago sin pagar. Con otra pasarela esa ruta no existe.

`confirm_payment` comprueba que la orden exista y que la tienda haya creado esa transacción para ella
antes de pedirle a la pasarela que cobre. Después
toma la referencia (bloqueo de asesoría, como la `Idempotency-Key`), bloquea la orden y registra
la confirmación en `payments`:

- aprobado a tiempo y por el total: 200 `ACCEPTED`, la orden queda `AWAITING_DISPATCH`
  (`OrderPaid`);
- aprobado a tiempo por otro monto: 202 `REFUND_REQUESTED`, la orden sigue `PENDING_PAYMENT` y se
  registra `RefundRequested(AMOUNT_MISMATCH)` por lo cobrado;
- aprobado tarde sobre una orden que esperaba el pago: 202 `REFUND_REQUESTED`. Igual que un
  rechazo tardío, la orden se vence en la misma transacción (`CANCELLED`, `PAYMENT_EXPIRED`) y
  libera su reserva sin esperar al job; después se registra `RefundRequested(LATE_PAYMENT)`, así
  la línea de tiempo muestra la cancelación antes que el reembolso;
- aprobado sobre una orden ya cancelada, o ya pagada con otra referencia: 202
  `REFUND_REQUESTED`, la orden no cambia y se registra `RefundRequested` (`LATE_PAYMENT`,
  `ORDER_CANCELLED` o `DUPLICATE_PAYMENT`, como en las reglas del dominio);
- rechazado: 200 `REJECTED`, registrado con monto 0. Si la orden esperaba el pago, se cancela y
  libera su reserva (`PAYMENT_REJECTED`, o `PAYMENT_EXPIRED` si el plazo ya había pasado); otro
  intento de pago requiere una orden nueva;
- la misma referencia otra vez devuelve lo registrado (mismo estado HTTP) sin aplicar nada ni
  pedir otro reembolso;
- un token que la tienda no creó: 422 `InvalidPaymentTokenError`; uno de otra orden: 409
  `PaymentConflictError`. En ninguno de los dos casos se cobra;
- el cliente aún no responde o la transacción venció: 409 `PaymentNotCompletedError`, sin cobro;
- la pasarela no responde: 503 `PaymentGatewayUnavailableError`. Repetir la petición es seguro.

Si la pasarela cobra y después falla la escritura en la base, la transacción queda `OPEN` y la
registra el [job de conciliación](#conciliar-los-pagos-job), o el propio cliente si reintenta.

`tests/integration/test_order_lifecycle_api.py` lanza seis pagos distintos a la vez sobre una
orden (uno se aplica, cinco piden reembolso), seis veces la misma confirmación (un solo pago), un
pago que espera una cancelación en curso y un pago contra el job de vencimiento, que termina en
orden pagada o cancelada, nunca en una mezcla.

`tests/integration/test_late_payment_outage.py` repite el pago tardío sin PostgreSQL y con la
conexión cortada al confirmar la transacción (no queda nada a medias y el mismo pago se
reintenta), y sin RabbitMQ (los eventos esperan en el outbox y salen en orden, la cancelación
antes que el reembolso). En `tests/integration/test_order_lifecycle_api.py`, tres pagos tardíos
distintos a la vez vencen la orden una sola vez y piden un reembolso cada uno, y un pago tardío
compite con el job de vencimiento:
gane quien gane, la orden se cancela una sola vez y el pago se devuelve una vez.

### Cómo verificar el pago, el monto cobrado y la conciliación

En PowerShell, desde la raíz del repositorio, con `.env` copiado de `.env.example`. El plazo de pago
baja a 1 minuto en la terminal 2 y el job de vencimiento (`orders-inventory-expirer`) **no** debe estar corriendo,
así se ve que es el pago el que vence la orden. El de conciliación tampoco, hasta el paso 5.

**Terminal 1**, la API en el puerto 8000:

```powershell
docker compose up -d --wait postgres rabbitmq
cd backend/orders-inventory
uv run --env-file ../../.env alembic upgrade head
uv run --env-file ../../.env orders-inventory-tenant
uv run --env-file ../../.env orders-inventory-seed
uv run --env-file ../../.env uvicorn orders_inventory.infrastructure.api.app:create_app --factory
```

**Terminal 2**, el plazo de 1 minuto y funciones para crear una orden, pagarla y leer sus eventos
del outbox:

```powershell
$api = "http://localhost:8000"
function Set-PaymentWindow($minutes) {
    $policies = (Invoke-RestMethod "$api/tenants/default").policies
    $policies.payment_window_minutes = $minutes
    (Invoke-RestMethod "$api/tenants/default/policies" -Method Put -ContentType "application/json" -Body ($policies | ConvertTo-Json)).policies.payment_window_minutes
}
Set-PaymentWindow 1
function New-Order {
    $body = @{ items = @(@{ sku = "MUG-003"; quantity = 2 }) } | ConvertTo-Json -Depth 3
    (Invoke-RestMethod "$api/orders" -Method Post -ContentType "application/json" -Headers @{ "Idempotency-Key" = [guid]::NewGuid() } -Body $body).order_id
}
function Send-Json($path, $body) {
    Invoke-RestMethod "$api$path" -Method Post -ContentType "application/json" -Body ($body | ConvertTo-Json)
}
function New-Transaction($id, $answer = @{}) {
    $transaction = Invoke-RestMethod "$api/orders/$id/payment-transactions" -Method Post
    Send-Json $transaction.url (@{ token = $transaction.token; approve = $true } + $answer) | Out-Null
    $transaction.token
}
function Confirm-Payment($id, $token) { Send-Json "/orders/$id/payment" @{ token = $token } }
function Show-Events($id) {
    docker compose exec postgres psql -U orderflow -d orders_inventory -c "SELECT position, event_type, payload->>'reason' AS reason, payload->>'amount' AS amount FROM outbox WHERE aggregate_id = '$id' ORDER BY position"
}
function Show-Mugs { Invoke-RestMethod "$api/products/MUG-003" | Select-Object sku, on_hand, reserved }
```

1. **Pago aprobado después del plazo.** Responde `REFUND_REQUESTED` con la orden ya `CANCELLED`
   por `PAYMENT_EXPIRED`, las 2 tazas vuelven a estar disponibles y el outbox muestra
   `OrderCreated`, `OrderCancelled` (`PAYMENT_EXPIRED`) y `RefundRequested` (`LATE_PAYMENT`), en ese
   orden.

   ```powershell
   $late = New-Order
   $lateToken = New-Transaction $late
   Show-Mugs
   Start-Sleep 65
   $payment = Confirm-Payment $late $lateToken
   $payment.result; $payment.order.status; $payment.order.cancel_reason
   Show-Mugs
   Show-Events $late
   ```

2. **Pago a tiempo sobre una orden cancelada por el cliente.** Responde `REFUND_REQUESTED`, la
   orden sigue cancelada por `CUSTOMER` y el reembolso dice `ORDER_CANCELLED`, no `LATE_PAYMENT`.

   ```powershell
   $cancelled = New-Order
   $token = New-Transaction $cancelled
   $cancel = Invoke-RestMethod "$api/orders/$cancelled/cancellation" -Method Post -ContentType "application/json" -Body '{"reason": "CUSTOMER"}'
   $cancel.status; $cancel.cancel_reason
   (Confirm-Payment $cancelled $token).result
   Show-Events $cancelled
   ```

3. **El mismo pago otra vez** devuelve lo registrado sin pedir otro reembolso: `Show-Events` sigue
   con un solo `RefundRequested`.

   ```powershell
   (Confirm-Payment $late $lateToken).result
   Show-Events $late
   ```

4. **La pasarela cobra otro monto.** Con el plazo de vuelta en 20 minutos (queda guardado en el
   tenant), la pasarela cobra 1000: responde `REFUND_REQUESTED`, la orden sigue `PENDING_PAYMENT` y
   el reembolso es `AMOUNT_MISMATCH` por 1000. Un segundo intento por el total la paga.

   ```powershell
   Set-PaymentWindow 20
   $mismatch = New-Order
   $payment = Confirm-Payment $mismatch (New-Transaction $mismatch @{ charged_amount = "1000" })
   $payment.result; $payment.order.status
   Show-Events $mismatch
   (Confirm-Payment $mismatch (New-Transaction $mismatch)).result
   ```

5. **Un cobro que la tienda no registró.** El `UPDATE` deja la transacción cobrada en la pasarela,
   como si la tienda hubiera fallado justo después del cobro: la orden sigue pendiente.

   ```powershell
   $lost = New-Order
   $token = New-Transaction $lost
   docker compose exec postgres psql -U orderflow -d orders_inventory -c "UPDATE simulated_webpay_transactions SET committed_at = now() WHERE token = '$token'"
   (Invoke-RestMethod "$api/orders/$lost").status
   ```

   En una **terminal 3**, la conciliación: el log `payments.reconciliation.run` muestra la orden en
   `registered` con `ACCEPTED`. Se detiene con Ctrl+C.

   ```powershell
   cd backend/orders-inventory
   uv run --env-file ../../.env orders-inventory-reconciler
   ```

   De vuelta en la terminal 2, la orden quedó `AWAITING_DISPATCH` con un solo `OrderPaid`:

   ```powershell
   (Invoke-RestMethod "$api/orders/$lost").status
   Show-Events $lost
   ```

Eventos publicados: `OrderCreated`, `OrderPaid`, `OrderCancelled`, `OrderDispatched`,
`OrderDelivered`, `OrderReturned`, `RefundRequested` y `StockAdjusted` (cada cambio de existencias:
ingreso, retiro, despacho y reingreso por retracto).
