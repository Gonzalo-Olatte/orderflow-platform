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
| Cuerpo malformado, tipo desconocido o documento que MongoDB no admite | Lo rechaza sin reencolar: pasa a `audit-catalog.events.dead` con un log `ERROR`. No bloquea a los siguientes ni se pierde. |
| MongoDB caído | No hace ack: cierra la conexión, el mensaje vuelve a la cola y reintenta. |
| RabbitMQ caído, o la cola fue borrada | Reconecta y vuelve a declarar la cola. |

Los reintentos esperan 1 segundo, luego 2, 4 y así hasta 30, al arrancar y en marcha; al lograr
conectar, la espera vuelve a 1. La cola se declara antes de tocar MongoDB, así que los eventos se
acumulan en ella aunque la base esté caída. Si se corta la conexión entre guardar y hacer el ack,
RabbitMQ vuelve a entregar el mensaje y el índice único evita el segundo registro.

Cada documento guarda el sobre del evento (`event_id`, `event_type`, `event_version`,
`aggregate_id`, `occurred_at`, `payload`), su `correlation_id`, `recorded_at` y `order_id`, que es
`null` en los eventos de producto (`StockAdjusted`, `ProductPriceChanged`). MongoDB guarda los
instantes con precisión de milisegundos.

Los logs `events.event.recorded`, `events.event.duplicate` y `events.message.rejected` llevan
`event_id` y `correlation_id`, el mismo identificador que registró orders-inventory al publicar.

## Calidad

Mismos gates que orders-inventory, en local (`make lint`, `make test`) y en el CI: Ruff (lint y
formato), mypy `strict`, pytest con cobertura del 100% de líneas y ramas y mutation testing del
dominio (`make mutation`).

`tests/integration/test_consumer.py` corre el consumidor contra MongoDB y RabbitMQ reales a través
de un proxy TCP que corta y restablece cada servicio, al arrancar y en marcha.
