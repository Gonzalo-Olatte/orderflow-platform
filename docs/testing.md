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
| Mutation testing del dominio           | Ningún mutante del dominio de los dos servicios sobrevive.          |
| Extremo a extremo                      | Las pruebas de `e2e/` en verde con los procesos reales de ambos servicios. |
| Seguridad                              | Sin vulnerabilidades conocidas altas con corrección, y todos los ataques en verde ([`security.md`](security.md)). |
| Panel                                  | Prettier, ESLint, `ng test` de cada proyecto con 100% de cobertura, `ng build` y los recorridos de Playwright. |

El check agregador `CI` falla si falla cualquier job; es el que exige la protección de ramas.

## Tipos de prueba

| Marcador      | Carpeta              | Alcance                                                             |
|---------------|----------------------|---------------------------------------------------------------------|
| `unit`        | `tests/unit/`        | En memoria, sin red ni base de datos. Dominio y casos de uso.       |
| `integration` | `tests/integration/` | Contra PostgreSQL, MongoDB y RabbitMQ reales (adaptadores, API).    |
| `e2e`         | `e2e/tests/`         | Los dos servicios juntos, cada uno en sus procesos reales.          |
| `security`    | `e2e/tests/security/` | Ataques a esos mismos procesos.                                    |

- El marcador se asigna solo según la carpeta (`tests/conftest.py`). Un test fuera de esas dos
  carpetas detiene la ejecución.
- `--strict-markers` impide usar marcadores no declarados.
- Las pruebas de integración **no se saltan**: si un servicio no responde, la prueba falla.
- En CI la infraestructura se levanta con el mismo `docker-compose.yml` que en local, con los valores
  de `.env.example`.

- **Test de arquitectura** (`tests/unit/architecture/`): `orders_inventory.domain` no importa
  frameworks ni librerías de infraestructura (FastAPI, SQLAlchemy, Pydantic, psycopg, clientes de
  RabbitMQ y MongoDB) ni las capas de aplicación o infraestructura. Además, una lista blanca solo
  admite la librería estándar (`sys.stdlib_module_names`) y el propio dominio: cualquier
  dependencia nueva de terceros también rompe la prueba. Los imports relativos están prohibidos en
  el dominio, para que ningún import escape de esas dos listas.

- **Caídas de la base y del broker** (`audit-catalog/tests/integration/test_consumer.py`): el
  consumidor se conecta a través de un proxy TCP que la prueba corta y restablece, al arrancar y en
  marcha. Al volver el servicio, cada evento debe quedar registrado exactamente una vez; si MongoDB
  no vuelve antes de agotar los reintentos, el evento debe quedar en la cola `.dead` con su causa.
- **Contrato de eventos** (`audit-catalog/tests/unit/contracts/`): los tipos que registra
  audit-catalog son los que publica orders-inventory; agregar uno en un solo lado falla.

- **Extremo a extremo** (`e2e/`, `make e2e`): proyecto uv aparte que levanta los cuatro procesos
  reales (API y relay de orders-inventory, consumidor y API de audit-catalog) sobre la
  infraestructura de `docker-compose.yml`, cada uno con el intérprete de su servicio. Cada prueba usa
  su propia base de PostgreSQL (migrada con Alembic), su base de MongoDB, su exchange y su cola, y
  los borra al terminar. Crea y cancela una orden por HTTP y espera que la línea de tiempo de
  audit-catalog sea exactamente lo que orders-inventory dejó en su outbox para esa orden (ids, tipos,
  orden, `correlation_id` y payload), sin duplicados aunque el cliente reintente con la misma
  `Idempotency-Key`. Una segunda prueba corta, con proxies TCP, PostgreSQL de la API (responde 500 sin
  crear nada), PostgreSQL del relay, RabbitMQ y MongoDB: la orden se crea y cancela igual, los
  eventos esperan en el outbox, la auditoría responde 503 mientras MongoDB no está, y al volver todo
  la línea de tiempo se completa sin pérdidas ni duplicados y sin que se caiga ningún proceso. No mide cobertura: no tiene código propio.

- **Panel** (`frontend/`, `make panel-test` y `make panel-e2e`): cada aplicación y cada librería corre
  sus pruebas de Vitest por separado. Después, Playwright abre los builds de producción con el shell
  y los cuatro remotos en puertos distintos. Comprueba el aislamiento de fallos: con `mf-carrito`
  caído, las demás vistas funcionan y el carrito muestra su error; un remoto que no contesta no frena
  el arranque; y "Reintentar" y recargar abren la vista cuando el remoto vuelve. Volver atrás
  también, salvo que haya fallado la descarga de su código.

Más adelante se suma, dentro del marcador `integration`:

- **Test de concurrencia de sobreventa:** varias reservas simultáneas sobre el mismo SKU nunca dejan
  stock negativo.

## Cobertura

- Se mide sobre el paquete de cada servicio (`orders_inventory`, `audit_catalog`) con cobertura de
  ramas. Cualquier valor por debajo de 100% hace fallar Pytest.
- En el panel se mide con Vitest sobre cada proyecto, también los archivos que ninguna prueba
  importa. Se excluyen los `index.ts` de las librerías, que solo reexportan, y `main.ts` y
  `bootstrap.ts`, que arrancan la página en el navegador y los ejercita Playwright.
- Exclusiones automáticas solo para código que no se ejecuta por diseño: `if TYPE_CHECKING:` y
  cuerpos `...` de los `Protocol`.
- `# pragma: no cover` solo se acepta con una justificación explícita en la descripción del PR.

## Mutation testing del dominio

La cobertura dice qué líneas se ejecutan; no dice si las pruebas detectarían un error en ellas.
Para el dominio, donde viven las reglas de stock y órdenes, se exige además que **ningún mutante
sobreviva**.

- Herramienta: [mutmut](https://github.com/boxed/mutmut) 3, configurada en `[tool.mutmut]` del
  `pyproject.toml` de cada servicio. Solo muta `src/<paquete>/domain/` y solo ejecuta
  `tests/unit/domain/`, sin cobertura.
- mutmut cambia el código de a un punto por vez (invierte condiciones, cambia operadores, borra
  argumentos, altera textos) y corre las pruebas que tocan esa función. Si ninguna falla, el
  mutante "sobrevive" y señala una regla sin prueba.
- `scripts/check-mutation.sh` corre mutmut y **falla si queda cualquier mutante sin matar**
  (sobreviviente, timeout, sospechoso o sin pruebas). `mutmut run` termina con código 0 aunque
  sobrevivan mutantes, por eso el script decide con `mutmut results`.
- Corre en CI en el job `Mutation testing · dominio`, una vez por servicio, que el check `CI` exige.
- Los mensajes de los errores de dominio se tratan como contrato, porque la API los devolverá al
  cliente en sus respuestas de error. Por eso las pruebas los comparan completos
  (`tests/unit/domain/helpers.py`, `raises_exactly`), y así mueren también los mutantes que
  alteran textos.
- Mutantes equivalentes: no se marcan con `# pragma: no mutate`; se elimina la redundancia del
  código o se escribe la prueba que distingue el comportamiento. Ejemplos:
  - `Money.of` convertía con `Decimal(x)` solo si `x` no era `Decimal`; `Decimal(Decimal)` es el
    mismo valor, así que la rama sobraba y se quitó.
  - `cancel_order` usaba `zip(..., strict=True)` sobre dos listas del mismo largo por construcción;
    ahora guarda pares `(producto, cantidad)` y no hay `strict` que mutar.
  - `quantize` solo usa el exponente del cuanto, así que `Decimal(1)` y `Decimal(2)` daban el
    mismo resultado; el cuanto se construye desde el texto `"1"`, que no admite un mutante
    equivalente.
  - Quitar `rounding=ROUND_HALF_EVEN` coincide con el contexto decimal por defecto; una prueba fija
    otro redondeo en el contexto y comprueba que `Money` no cambia.
  - `retract_order` pasaba una comprobación de reserva que nunca se ejecutaba (una orden entregada
    ya no reserva stock); la comprobación se separó en `_check_reservation` y solo la usan los
    servicios que liberan o consumen una reserva.

Resultado al cierre del Sprint 2, en orders-inventory: 880 mutantes, 880 muertos (menos de un
minuto en Linux). El job de
CI falla si sobrevive uno solo, así que el número vigente está en su última corrida.

En Windows mutmut funciona de forma nativa, pero al correr en paralelo puede marcar como timeout
mutantes que sí mueren; el resultado que vale es el del job de CI en Linux.

## Ejecución local

```bash
make up                # infraestructura con healthchecks
make test              # gate completo: unit + integración con cobertura 100%
make test-unit         # rápido, sin servicios ni cobertura
make test-integration  # solo pruebas contra los servicios reales
make mutation          # mutation testing del dominio; falla si sobrevive un mutante
make security          # vulnerabilidades conocidas y ataques a los servicios reales
```

`make` carga `.env`, así que las pruebas usan los mismos puertos y credenciales que `docker compose`.
Desde la carpeta de un servicio: `uv run --env-file ../../.env pytest`, o `uv run pytest -m unit --no-cov`
para las unitarias, que no usan servicios.
