# Estrategia de pruebas y gate de despliegue

El gate de pruebas es una regla **independiente** de Ruff y mypy: el código puede estar limpio y bien
tipado, y aun así no avanza si falla una sola prueba o si baja la cobertura.

## Regla de promoción

Ningún cambio entra a `development`, ni se promueve `development` → `QA` → `master` (incluido un
`hotfix/`), si falla cualquiera de estos pasos del check `CI`:

| Paso                                   | Qué exige                                                           |
|----------------------------------------|---------------------------------------------------------------------|
| Ruff lint y formato                    | `ruff check .` y `ruff format --check .` sin hallazgos.             |
| mypy                                   | Modo `strict` sin errores.                                          |
| Pytest unitario                        | Todas las pruebas `unit` en verde.                                  |
| Pytest unitario + integración          | Todas las pruebas en verde contra servicios reales.                 |
| Cobertura                              | **100%** de líneas y ramas (`--cov-branch`, `fail_under = 100`).    |
| Frontend (cuando exista)               | `ng test` headless con 100% de cobertura y `ng build`.              |

El check agregador `CI` falla si falla cualquier job; es el que exige la protección de ramas.

## Tipos de prueba

| Marcador      | Carpeta              | Alcance                                                             |
|---------------|----------------------|---------------------------------------------------------------------|
| `unit`        | `tests/unit/`        | En memoria, sin red ni base de datos. Dominio y casos de uso.       |
| `integration` | `tests/integration/` | Contra PostgreSQL, MongoDB y RabbitMQ reales (adaptadores, API).    |

- El marcador se asigna solo según la carpeta (`tests/conftest.py`). Un test fuera de esas dos
  carpetas detiene la ejecución.
- `--strict-markers` impide usar marcadores no declarados.
- Las pruebas de integración **no se saltan**: si un servicio no responde, la prueba falla.
- En CI la infraestructura se levanta con el mismo `docker-compose.yml` que en local, con los valores
  de `.env.example`.

- **Test de arquitectura** (`tests/unit/architecture/`): `orders_inventory.domain` no importa
  frameworks ni librerías de infraestructura (FastAPI, SQLAlchemy, Pydantic, psycopg, clientes de
  RabbitMQ y MongoDB) ni las capas de aplicación o infraestructura.

Más adelante se suma, dentro del marcador `integration`:

- **Test de concurrencia de sobreventa:** varias reservas simultáneas sobre el mismo SKU nunca dejan
  stock negativo.

## Cobertura

- Se mide sobre el paquete de cada servicio (`orders_inventory`, `audit_catalog`) con cobertura de
  ramas. Cualquier valor por debajo de 100% hace fallar Pytest.
- Exclusiones automáticas solo para código que no se ejecuta por diseño: `if TYPE_CHECKING:` y
  cuerpos `...` de los `Protocol`.
- `# pragma: no cover` solo se acepta con una justificación explícita en la descripción del PR.

## Ejecución local

```bash
make up                # infraestructura con healthchecks
make test              # gate completo: unit + integración con cobertura 100%
make test-unit         # rápido, sin servicios ni cobertura
make test-integration  # solo pruebas contra los servicios reales
```

`make` carga `.env`, así que las pruebas usan los mismos puertos y credenciales que `docker compose`.
Desde la carpeta de un servicio: `uv run pytest`, `uv run pytest -m unit --no-cov`, etc.
