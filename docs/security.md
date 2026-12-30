# Pruebas de seguridad

Buscan vulnerabilidades **conocidas** (publicadas en bases de datos) y **desconocidas** (atacando el
propio software). Un solo comando las corre todas y termina con un resumen por categoría:

```bash
make up                          # PostgreSQL, MongoDB y RabbitMQ
make security                    # o, sin make: bash scripts/security.sh
bash scripts/security.sh deps    # una categoría: deps code secrets workflows images attacks
```

Requiere Docker y uv. En Windows se ejecuta en Git Bash.

## Qué cubre

| Categoría | Qué revisa | Cuándo falla |
|-----------|------------|--------------|
| `deps` | Cada `uv.lock` y el `package-lock.json` del panel contra [OSV](https://osv.dev). | Vulnerabilidad alta o crítica con corrección disponible, o paquete malicioso. Las demás se muestran. |
| `code` | Análisis estático de seguridad del código Python (reglas `S` de Ruff, también en `make lint`). | Cualquier hallazgo sin una excepción explicada, en la línea o en `ruff.toml`. Las pruebas no se analizan. |
| `secrets` | Credenciales en todo el historial de Git, merges incluidos (Gitleaks). | Cualquier credencial, o si no pudo leer el historial. |
| `workflows` | Configuración de GitHub Actions (zizmor). | Hallazgo medio o mayor. |
| `images` | Imágenes de `docker-compose.yml` (Trivy). | No falla por vulnerabilidades: informa. Si no pudo analizar una imagen falla, salvo en un PR, donde el resumen dice `no analizado`. Su corrección depende de cada fabricante (ver [Excepciones](#excepciones-aceptadas)). |
| `attacks` | Ataques a los procesos reales de ambos servicios: `e2e/tests/security/`. | Cualquier prueba que no pase. |

Los ataques son cinco grupos:

- **Fuzzing de las APIs** (`test_api_fuzz.py`): peticiones válidas e inválidas generadas desde el
  OpenAPI de cada servicio. Ninguna puede dar 500, salirse del contrato ni mostrar trazas, consultas
  o nombres internos.
- **Mensajes hostiles** (`test_message_fuzz.py`): por RabbitMQ y WebSocket, malformados, enormes,
  repetidos o desordenados. Nada detiene el consumidor, bloquea la cola ni cambia la línea de tiempo
  de otra orden, y ningún mensaje se pierde: queda registrado o en `.dead`.
- **Abuso de reglas de negocio** (`test_business_abuse.py`): compras simultáneas, claves de
  idempotencia reutilizadas, precios y cantidades alterados, pagos repetidos, tardíos o ajenos,
  cancelaciones y devoluciones encadenadas. Después de cada ataque se revisa en la base que stock,
  órdenes y pagos cuadren (`RULES` en `support.py`).
- **Consumo de recursos** (`test_resource_limits.py`): cuerpos y mensajes enormes, ráfagas y clientes
  que desaparecen.
- **Páginas de otros sitios** (`test_foreign_origins.py`): solo el panel obtiene permiso para enviar
  JSON a las APIs y solo él abre `/ws`; otro origen, aunque se le parezca, no.

## Cómo leer el resultado

El comando termina con `ok` o `FALLA` por categoría y sale con código distinto de 0 si algo falló.
`attacks` muestra además cuántas pruebas pasaron en cada grupo y la **semilla** del fuzzing.

El fuzzing es reproducible: la misma semilla y cantidad de ejemplos generan exactamente los mismos
casos. En `e2e/security-report/` (fuera de Git) quedan `fuzz.json`, con la semilla y una huella de lo
generado, y un archivo por cada falla con el caso reducido al mínimo. Para repetir una corrida:

```bash
SECURITY_FUZZ_SEED=876000433 SECURITY_FUZZ_EXAMPLES=150 bash scripts/security.sh attacks
```

| Versión | Dónde | Semilla y tamaño |
|---------|-------|------------------|
| Corta | Cada PR (`ci.yml`), obligatoria | Fija (314), 15 ejemplos por operación |
| Larga | Cada lunes o a pedido (`security.yml`) | Al azar, 300 ejemplos |

La larga corre, programada o a pedido, solo cuando `security.yml` está en `master`: es una regla de GitHub. Como el
repositorio es público, en GitHub el log muestra la semilla y qué prueba falló, pero no el caso: se
obtiene en local con esa semilla.

## Qué hacer con un hallazgo

1. Registrarlo con severidad, pasos, impacto y causa. Los detalles que permitan explotarlo **no** van a
   GitHub ni a ClickUp hasta que esté corregido.
2. Alto o crítico: se corrige en su causa, con una prueba que falle sin la corrección. Medio o bajo: va
   al backlog con la decisión del Product Owner.
3. Si se acepta, se anota abajo con motivo, responsable y fecha de revisión. Las de dependencias van
   también en `osv-scanner.toml` con `ignoreUntil`: al vencer, vuelven a fallar.

## OWASP API Security Top 10 (2023)

| Categoría | Estado | Prueba o motivo |
|-----------|--------|-----------------|
| API1 Autorización a nivel de objeto | Pendiente | Aún no hay usuarios ni sesión: `GET /orders` lista las órdenes de todos y quien conoce un id accede a él. [Tarea de acceso](https://app.clickup.com/t/1dffe4jf9pr). |
| API2 Autenticación | Pendiente | [Tarea de acceso](https://app.clickup.com/t/1dffe4jf9pr). |
| API3 Autorización a nivel de propiedad | Cubierta en la entrada | Un campo no admitido da 422: [`test_unknown_fields_are_rejected_by_name`](../backend/orders-inventory/tests/unit/infrastructure/api/test_request_limits.py), [`test_price_and_quantity_cannot_be_altered`](../e2e/tests/security/test_business_abuse.py). Quién puede ver cada campo depende de la [tarea de acceso](https://app.clickup.com/t/1dffe4jf9pr). |
| API4 Consumo de recursos sin límite | Parcial | Topes de cuerpo, líneas, página y mensaje: [`test_resource_limits.py`](../e2e/tests/security/test_resource_limits.py). En el backlog: [límites por cliente](https://app.clickup.com/t/1dffe4jfc2t) y [paginación de productos](https://app.clickup.com/t/1dffe4jfc2v). |
| API5 Autorización a nivel de función | Pendiente | Los [permisos por rol](roles-and-permissions.md) están definidos, pero aún no se exigen: cualquiera puede ajustar stock o políticas. Tareas: [exigirlos](https://app.clickup.com/t/1dffe4jg4a3) y [probarlos](https://app.clickup.com/t/1dffe4jf9pr). |
| API6 Flujos de negocio sensibles | Parcial | Sobreventa, doble cobro y devoluciones repetidas: [`test_business_abuse.py`](../e2e/tests/security/test_business_abuse.py). En el backlog: [órdenes sin pagar que retienen stock](https://app.clickup.com/t/1dffe4jfc2u). |
| API7 SSRF | No aplica | Ningún servicio pide una URL que entregue el cliente. Las de la marca solo se guardan y las muestra el navegador. |
| API8 Configuración insegura | Cubierta | Errores sin datos internos: [`test_api_fuzz.py`](../e2e/tests/security/test_api_fuzz.py); `workflows`, `secrets` e `images`; puertos solo en `127.0.0.1`. Desde un navegador, solo los orígenes configurados leen las APIs, les envían JSON y abren `/ws`: [`test_foreign_origins.py`](../e2e/tests/security/test_foreign_origins.py). Las APIs no se publican todavía. |
| API9 Inventario de APIs | Cubierta | Lo publicado es lo documentado: el fuzzing recorre todo `/openapi.json` y falla ante una respuesta no declarada: [`test_api_fuzz.py`](../e2e/tests/security/test_api_fuzz.py). |
| API10 Consumo inseguro de otras APIs | Cubierta | La respuesta de la pasarela se compara con el monto y la orden antes de aceptar el pago: [`test_order_lifecycle.py`](../backend/orders-inventory/tests/unit/application/test_order_lifecycle.py). Los eventos de RabbitMQ se validan como entrada externa: [`test_message_fuzz.py`](../e2e/tests/security/test_message_fuzz.py). |

## Excepciones aceptadas

| Qué | Motivo | Responsable | Revisar |
|-----|--------|-------------|---------|
| Vulnerabilidades de las imágenes oficiales de PostgreSQL, MongoDB y RabbitMQ | Están en `gosu`, en herramientas de línea de comandos y en paquetes del sistema, no en código del proyecto. Las etiquetas más nuevas, revisadas el 2026-12-21, tampoco las corrigen. Las imágenes son solo de desarrollo y CI, con puertos en `127.0.0.1`. | Gonzalo Olatte | 2027-03-21, o antes de desplegar |

## Riesgos abiertos

- **Sin autenticación ni permisos exigidos.** Los servicios no deben exponerse a Internet hasta la
  [tarea de acceso](https://app.clickup.com/t/1dffe4jf9pr).
- **Sin límites de uso por cliente**: [tarea](https://app.clickup.com/t/1dffe4jfc2t).
- **Órdenes sin pagar que retienen stock** hasta que vencen: [tarea](https://app.clickup.com/t/1dffe4jfc2u).
- **Lista de productos sin paginación**: [tarea](https://app.clickup.com/t/1dffe4jfc2v).
- **Hallazgos bajos** pendientes: [tarea](https://app.clickup.com/t/1dffe4jfc2w).
- **La pasarela es simulada**, solo para desarrollo y demostración.
