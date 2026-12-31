# Especificación de UI · panel de OrderFlow

Esta especificación define qué muestra el panel Angular del Sprint 4, de dónde saca cada dato, cómo
se comporta ante errores y cómo cambia su aspecto según el tenant. Las tareas 4.1 a 4.4 y 4.9 se
construyen contra este documento; cualquier cambio de pantalla o de texto se hace primero aquí.

- **Tema visual vigente:** el de §3.2, Guía de despacho, ya construido en `frontend/styles.css` y
  `libs/ui`. Donde Figma o la maqueta muestren otros colores o una barra lateral, manda este documento.
- **Pantallas en Figma:** [OrderFlow · panel](https://www.figma.com/design/55s61JcvMu65g6bxtjv26M): 14 pantallas en claro y 14 en oscuro, con los colores como variables. La pantalla de ejemplo del tenant Tienda Andes se agrega cuando se reinicie el límite del plan gratuito de Figma.
- **Maqueta navegable:** [`docs/ui/wireframe.html`](ui/wireframe.html), abrir en el navegador; los
  selectores de arriba cambian de tenant, de estado de conexión y de estado de la vista.
- **Tokens de marca de ejemplo:** [`docs/ui/brand-tokens.example.json`](ui/brand-tokens.example.json).

## 1. Stack del panel

Las versiones exactas están fijadas en [`frontend/package.json`](../frontend/package.json) y su lockfile.

| Pieza                  | Decisión                                                                                                                                                                                                               |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Framework              | Angular 22.3, TypeScript 6.0 en modo estricto (Angular 22 todavía no admite TypeScript 7), Node 26 LTS                                                                                                                 |
| Componentes            | Standalone, sin NgModules; detección de cambios sin zone.js, con `OnPush` (por defecto desde la 22)                                                                                                                    |
| Estado                 | Signals; `resource`/`httpResource` para lecturas; servicios por dominio                                                                                                                                                |
| Formularios            | Signal Forms (estables desde la 22)                                                                                                                                                                                    |
| Plantillas             | Control de flujo `@if`, `@for`, `@defer` para cargar vistas bajo demanda                                                                                                                                               |
| HTTP                   | `HttpClient` con Fetch. El cliente de cada API se genera desde su OpenAPI, con `Idempotency-Key` como parámetro obligatorio donde corresponde. Los errores `{error, detail}` llegan a las vistas como `ApiError`       |
| Tiempo real            | WebSocket nativo envuelto en un servicio con signals (estados de §6)                                                                                                                                                   |
| Pruebas                | Vitest para `ng test` (cobertura 100 %), Playwright para recorridos                                                                                                                                                    |
| Workspace              | Workspace del CLI de Angular con un solo `package.json`. Se evaluó Nx y se descartó por ahora: su ventaja es construir solo lo que cambió, y los ocho proyectos se construyen y prueban completos en un par de minutos |
| Estilos                | CSS propio, sin framework: los tokens (§3.1 y §3.2) son variables CSS en `frontend/styles.css`, así la marca del tenant cambia en ejecución sin recompilar; íconos SVG en línea                                        |
| Componentes accesibles | En `libs/ui`, compartidos por el shell y los remotos. Los diálogos usan el elemento `<dialog>` del navegador, que ya atrapa el foco                                                                                    |

### 1.1 Arquitectura: micro frontends con Native Federation

**Decisión (Gonzalo, 16-12-2026):** el panel se construye como micro frontends. Debe demostrar
despliegue independiente y aislamiento de fallos por dominio, y servir de base para seguir
creciendo. La alternativa evaluada, una sola app modular, cuesta menos en CI, pero no demuestra
ninguna de las dos cosas.

**Herramienta:** `@angular-architects/native-federation` sobre el builder ESBuild de Angular, con
módulos ES nativos y _import maps_. Se descarta Module Federation de webpack porque el builder de
webpack está deprecado en Angular 22. Se usa la versión 22.3, que sigue los números de Angular y trae
el orquestador v4 (`@softarc/native-federation-orchestrator`). El paquete con sufijo `-v4` es solo
para Angular 20 y 21.

**Piezas** (un workspace Angular en `frontend/`, con las aplicaciones en `apps/` y las librerías en
`libs/`, que se importan como `@orderflow/ui`, `@orderflow/api` y `@orderflow/live`):

| Proyecto       | Tipo     | Contenido                                                                                                                                                             | Puerto local |
| -------------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------ |
| `shell`        | host     | Barra superior con la cuenta y el carrito, barra de búsqueda, marca del tenant, conexión en vivo, sesión (4.11), rutas de primer nivel, página de error por remoto    | 4200         |
| `mf-catalogo`  | remoto   | Catálogo y stock (§5.1)                                                                                                                                               | 4201         |
| `mf-carrito`   | remoto   | Carrito (§5.2)                                                                                                                                                        | 4202         |
| `mf-ordenes`   | remoto   | Lista, creación y detalle de órdenes (§5.3 a §5.5)                                                                                                                    | 4203         |
| `mf-auditoria` | remoto   | Línea de tiempo (§5.6)                                                                                                                                                | 4204         |
| `libs/ui`      | librería | Tokens de marca como variables CSS, componentes base (tarjeta de producto, insignia, código de barras, diálogo, íconos, selector de modo, estados vacío/error, toast) | —            |
| `libs/api`     | librería | Clientes de orders-inventory y audit-catalog generados desde su OpenAPI, tiempo máximo de espera, errores `{error, detail}` y permisos (§4.1)                         | —            |
| `libs/live`    | librería | Servicio WebSocket con signals (estados de §6) y suscripciones por canal                                                                                              | —            |

**Contrato entre el shell y los remotos:**

- Cada remoto expone una sola entrada, `./routes`, con sus rutas hijas. El shell monta
  `/catalogo`, `/carrito`, `/auditoria`, `/ordenes/:id/auditoria` y `/ordenes` con
  `loadRemoteModule`. Las dos rutas de auditoría se declaran **antes** que `/ordenes`, para que la
  auditoría cargue solo `mf-auditoria` y siga funcionando con `mf-ordenes` caído.
- Las URLs de los remotos salen de `federation.manifest.json`, que se sirve aparte por entorno
  (local, CI, nube). Cambiar un remoto de versión no exige recompilar el shell.
- Las direcciones de las dos APIs salen de `config.json`, que también se sirve por entorno.
- Angular, RxJS, `libs/ui`, `libs/api` y `libs/live` se comparten como _singleton_, siempre en una
  sola copia y servidas por el shell: ningún remoto depende de archivos de otro remoto. El workspace
  tiene un solo `package.json`, así que un mismo build siempre usa las mismas versiones. El riesgo
  real es desplegar un remoto viejo junto a un shell nuevo. Por eso cada build publica en su
  `remoteEntry.json` la versión del workspace, y el paso de despliegue compara cada remoto contra el
  manifiesto del entorno y se niega a mezclar versiones mayores distintas. Un cambio incompatible en
  `libs/*` sube la versión mayor y obliga a desplegar el shell y todos los remotos juntos.
- `federation.manifest.json` y cada `remoteEntry.json` se sirven con `Cache-Control: no-cache`; los
  bundles con hash en el nombre se pueden guardar en caché sin límite.
- Los remotos no se importan entre sí ni se comunican directamente. Lo compartido pasa por
  servicios de las librerías: la marca y la sesión (las provee el shell), la conexión en vivo (una
  sola por pestaña) y el carrito activo (`CartStore` en `libs/api`: su última lectura, y en el
  navegador su id con los SKU, cantidades y precios vistos; todas las pestañas comparten el mismo). El shell lo usa para la insignia del carrito en la barra superior; `mf-catalogo` lo
  usa para "Agregar al carrito" y `mf-carrito` para mostrarlo. Así la insignia y el botón de agregar
  funcionan aunque `mf-carrito` esté caído.
- Navegar de un dominio a otro se hace con rutas (por ejemplo, "Ver auditoría" navega a
  `/ordenes/:id/auditoria`), nunca cargando componentes de otro remoto.
- Una página recibe como `input` los parámetros de su ruta (`:id`). Los de consulta (`?q=`) los lee
  de `ActivatedRoute`: así `?id=` no puede pasar por un número de orden.

**Aislamiento de fallos:**

- El arranque del shell no depende de los remotos: `initFederation` registra solo al shell, y cada
  remoto se registra con `initRemoteEntry` al entrar a su ruta. Pasarle el manifiesto completo haría
  que el arranque esperara a todos, sin límite de tiempo. Cada paso de la carga espera 10 s como
  máximo, incluido el código que el remoto descarga al abrir sus propias rutas. Si tarda, el shell
  avisa "Cargando la vista…".
- Si un remoto no carga (imagen caída, manifiesto apuntando mal, error al iniciar), el shell muestra
  en el área de contenido el estado de error de §4 con "Reintentar". La barra superior, la marca, la
  conexión en vivo y los demás remotos siguen funcionando. La barra del navegador conserva la
  dirección pedida. "Reintentar" carga el remoto sin recargar la página; solo si lo que falló fue la
  descarga de su código la recarga, porque el navegador no vuelve a pedir un módulo que ya falló.
  Recargar o volver atrás también intenta abrir la vista de nuevo; si falló la descarga del código,
  volver atrás no alcanza y hay que recargar, que es lo que hace "Reintentar".
- Un error al cargar el remoto se captura en la ruta del shell (`withNavigationErrorHandler`). Un error en ejecución dentro de un remoto lo registra el `ErrorHandler` global y muestra
  un toast, sin desmontar la barra superior ni los demás remotos.
- Prueba obligatoria (Playwright, en CI): con `mf-carrito` caído, el catálogo, las órdenes y la
  auditoría funcionan y el carrito muestra su error.

**Desarrollo, CI y despliegue:**

- `npm run dev` levanta el shell y los cuatro remotos a la vez; `make up` los incluye en Docker
  Compose (4.5).
- CI construye y prueba cada proyecto por separado (`ng test` con cobertura 100 % por remoto y por
  librería) y luego corre los recorridos Playwright sobre el shell con los remotos reales.
- Cada remoto y el shell son una imagen propia (servidor estático); el manifiesto de cada entorno
  apunta a ellas. Un remoto se puede desplegar solo, sin tocar los demás.
- Las reglas de límites se verifican en CI: un remoto solo importa de `libs/*`.

**Impacto en el backlog:** la 4.1 crea el workspace, el shell, los cuatro remotos vacíos, las tres
librerías, el manifiesto y la prueba de aislamiento. Las 4.2 a 4.4 y la 4.9 construyen cada una su
remoto. La 4.5 agrega una imagen por remoto y el manifiesto por entorno. La 4.6 suma un ADR de micro
frontends.

**Criterios de diseño fijo** (decisión de Gonzalo, 17-12-2026): no abren tareas nuevas, se suman a
los criterios de aceptación de tareas que ya existen.

| Tarea                | Criterio que se suma                                                                                                                                                                                                                 |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 4.2 Catálogo y stock | Tarjetas con foto (`of-product-card`), no una tabla densa; el estado del stock se lee por color, texto e ícono a la vez, nunca solo por color                                                                                        |
| 4.3 Órdenes          | `Idempotency-Key` visible bajo el número de orden y copiable; cancelar pide confirmación y la tabla muestra el stock liberado                                                                                                        |
| 4.4 Auditoría        | Cada evento en dos capas: la frase para el operador y debajo el evento técnico con hora exacta; al expandir, el JSON completo                                                                                                        |
| 4.9 Tiempo real      | Línea de eventos de 40 px con los contadores del día y los últimos eventos; simulador "Dos compradores, una chaqueta" con el log de la transacción (bloqueo, espera, 409 y reintento con la misma clave que devuelve la misma orden) |

## 2. Alcance

| Vista                              | Ruta                                                       | Tarea | Fuente de datos                                                                              |
| ---------------------------------- | ---------------------------------------------------------- | ----- | -------------------------------------------------------------------------------------------- |
| Catálogo y stock                   | `/catalogo`                                                | 4.2   | orders-inventory `/products` (precio, stock) + audit-catalog `/catalog/products` (atributos) |
| Carrito                            | `/carrito`                                                 | 4.9   | orders-inventory `/carts`                                                                    |
| Órdenes: lista, creación y detalle | `/ordenes`, `/ordenes/nueva`, `/ordenes/:id`               | 4.3   | orders-inventory `/orders`                                                                   |
| Línea de tiempo de auditoría       | `/auditoria` (buscar una orden) y `/ordenes/:id/auditoria` | 4.4   | audit-catalog `/orders/{id}/timeline`                                                        |

Fuera de alcance: inicio de sesión y exigencia de permisos (4.11), administración de tenants y edición
de la marca (la marca se lee, no se edita desde el panel).

### Reglas de origen de datos

- **Precio y stock vienen solo de orders-inventory.** El catálogo de audit-catalog aporta atributos
  dinámicos y nunca es fuente de precio ni de stock, aunque un atributo tenga un nombre parecido.
- Cada vista combina las dos APIs por `sku`. Si audit-catalog no responde, la vista se muestra igual
  sin atributos y con un aviso en su lugar (ver §8); si orders-inventory no responde, la vista
  entera queda en estado de error, porque sin precio ni stock no hay nada confiable que mostrar.
- Las órdenes se modifican solo por REST con `Idempotency-Key` cuando el endpoint la pide. La
  conexión en vivo (§6) solo informa; nunca cambia datos.

## 3. Tenant: marca y políticas

Un tenant es un cliente de la plataforma con su propia marca y sus propias políticas. El panel
siempre trabaja dentro de un tenant. Al iniciar lee sus políticas y su moneda de orders-inventory con
`GET /tenants/{id}`: `currency`, `policies` (`timezone`, `locale`, `payment_window_minutes`,
`retract_days`, `cart_ttl_minutes`, `max_order_lines`, `couriers`, `low_stock_threshold`) y
`effective_max_order_lines`.

- **Una sola moneda por tenant.** Todos los montos de la interfaz se muestran en esa moneda; el panel
  no ofrece selector de moneda ni convierte montos.
- **Zona horaria del tenant.** Todas las fechas y plazos (pagar antes de, retracto, vencimiento del
  carrito, línea de tiempo) se muestran en la zona horaria del tenant. La API entrega UTC; la
  conversión ocurre solo al mostrar. El tenant de demostración es chileno (`America/Santiago`): el
  criterio de la 4.3 "hora de Chile" se cumple como caso particular de esta regla.
- **Formatos según el `locale` del tenant.** Montos con los decimales de la moneda (CLP sin
  decimales: `$10.000` en `es-CL`; USD con 2: `$10.00` en `en-US`), fechas `16-12-2026 18:40`. El
  `locale` es una política del tenant, con `es-CL` por defecto.
- **Plazos, envío y máximo de líneas por orden** son políticas del tenant; el panel los lee y no los
  fija en el código. También el umbral de "pocas unidades" del catálogo (`low_stock_threshold`, por
  defecto 5). El máximo que se muestra es siempre `effective_max_order_lines`: `max_order_lines` es
  `null` si el tenant no define uno propio.
- **Envío:** `couriers` es la lista de couriers con los que despacha la tienda. Con una lista, el
  formulario de despacho ofrece solo esos; vacía, el courier es texto libre. La API rechaza con 422
  uno que no esté en la lista. No hay costo de envío.
- **Permisos:** cada botón está ligado a un permiso de
  [`docs/roles-and-permissions.md`](roles-and-permissions.md), que dice qué roles lo tienen (§4.1).
  Hasta la 4.11 todos están habilitados y el panel muestra juntas las acciones de tienda y las de
  cliente.
- **Cómo se resuelve el tenant actual queda abierto** hasta la 4.11 (autenticación). Hasta entonces
  el panel usa el tenant por defecto que también usa audit-catalog.

### 3.1 Tokens de marca (contrato para la 3.12)

La marca es un documento por tenant que audit-catalog guarda en MongoDB. El panel la lee al iniciar
con `GET /tenants/{id}/brand` de audit-catalog, que siempre responde todos los tokens, y la aplica
como variables CSS (`--of-color-primary`, etc.). Se reemplaza con `PUT` en la misma ruta, que acepta
solo los tokens propios. Estos son sus nombres y tipos:

| Token                                            | Tipo                                     | Uso en la interfaz                                                                  |
| ------------------------------------------------ | ---------------------------------------- | ----------------------------------------------------------------------------------- |
| `tenant_id`                                      | texto                                    | Identificador del tenant                                                            |
| `display_name`                                   | texto                                    | Nombre junto al logo, en la barra superior                                          |
| `colors.primary`                                 | color `#RRGGBB`                          | Barra superior y botón principal                                                    |
| `colors.on_primary`                              | color                                    | Texto e íconos sobre `primary`                                                      |
| `colors.accent`                                  | color                                    | Indicadores activos, foco, resaltado de cambios en vivo                             |
| `colors.background`                              | color                                    | Fondo de la página                                                                  |
| `colors.surface`                                 | color                                    | Tarjetas, tablas y diálogos                                                         |
| `colors.text`                                    | color                                    | Texto principal                                                                     |
| `colors.text_muted`                              | color                                    | Texto secundario                                                                    |
| `colors.border`                                  | color                                    | Bordes y divisores                                                                  |
| `colors.success` / `warning` / `danger` / `info` | color                                    | Estados, avisos y errores (§8)                                                      |
| `colors.on_status`                               | color                                    | Texto de las insignias sobre `success`/`warning`/`danger`/`info`                    |
| `colors.focus_on_primary`                        | color                                    | Reservado: el tema actual dibuja el foco y la conexión de la barra con `on_primary` |
| `icons.logo`                                     | URL de imagen (SVG o PNG)                | Logo de la barra superior, 42 × 42 px                                               |
| `icons.favicon`                                  | URL de imagen                            | Ícono de la pestaña                                                                 |
| `icons.set`                                      | `outlined` \| `rounded` \| `sharp`       | Estilo del juego de íconos de la interfaz                                           |
| `images.empty_catalog`                           | URL de imagen                            | Ilustración del catálogo vacío                                                      |
| `images.empty_orders`                            | URL de imagen                            | Ilustración de "aún no hay órdenes"                                                 |
| `images.empty_cart`                              | URL de imagen                            | Ilustración del carrito vacío                                                       |
| `images.empty_timeline`                          | URL de imagen                            | Ilustración de "aún no hay eventos"                                                 |
| `images.error`                                   | URL de imagen                            | Ilustración de los estados de error de página                                       |
| `typography.font_family`                         | texto                                    | Fuente del texto; se cae a la fuente del sistema                                    |
| `typography.heading_family`                      | texto                                    | Fuente de los títulos; por defecto la misma que `font_family`                       |
| `radius`                                         | `none` \| `small` \| `medium` \| `large` | Redondeo de botones y tarjetas: 0, 4, 8 y 14 px                                     |
| `scheme`                                         | `light` \| `dark` \| `system`            | Esquema claro, oscuro o el que prefiera el usuario (§3.2); por defecto `system`     |

Reglas del contrato:

- Todos los tokens son opcionales; el que falte toma el valor de la **marca por defecto de
  OrderFlow**. Si la API de marca no responde, el panel arranca con la marca por defecto, sin error
  visible para el usuario (se registra en consola).
- Contraste mínimo WCAG AA. Texto, ≥ 4,5:1: `text` y `text_muted` sobre `background` y `surface`,
  `on_primary` sobre `primary`, `on_status` sobre `success`/`warning`/`danger`/`info`, y esos cuatro
  colores sobre `surface` cuando se usan como texto. Elementos que no son texto, ≥ 3:1: `accent`
  sobre `surface` (foco y resaltados) y `focus_on_primary` sobre `primary`. El punto de
  conexión de la barra no depende de los colores de estado: se dibuja con `on_primary` (relleno,
  contorno o tachado) y lleva texto. La API rechaza al guardar una marca
  que no lo cumpla, medida con los valores por defecto puestos; el panel no recalcula colores.
- Las imágenes son URLs `https` (o rutas del propio panel); no se acepta `data:`. La API no descarga
  las imágenes, así que no revisa su contenido: el panel las muestra siempre con `<img>` (o
  `<link rel="icon">`), que no ejecuta los scripts de un SVG, y nunca las incrusta en la página. Toda
  imagen lleva texto alternativo genérico (`"Logo de {display_name}"`).
- La moneda, la zona horaria y los plazos **no** son tokens de marca: los entrega orders-inventory
  (§3). La moneda es la de venta, se fija al crear el tenant y no se edita; las demás son políticas
  que el tenant puede cambiar.

### 3.2 Tema visual: Guía de despacho

El panel se ve como lo que gestiona: cada producto es una etiqueta de bodega, con su código de barras
y una línea de corte, y cada orden, una guía de despacho. Gonzalo eligió esta dirección el 28-12-2026 entre dos versiones
navegables. Reemplaza a las evaluadas antes (Neo-Logistics, Bento Retail y Editorial).

- **Un solo tema**, en claro y oscuro. Los tokens están en
  [`frontend/styles.css`](../frontend/styles.css):

  | Token     | Claro     | Oscuro    | Uso                         |
  | --------- | --------- | --------- | --------------------------- |
  | `--bg`    | `#cfa673` | `#17120d` | Fondo de la página (cartón) |
  | `--card`  | `#ffffff` | `#2a2119` | Etiquetas, menús y diálogos |
  | `--text`  | `#1a1511` | `#f6ecdf` | Texto principal             |
  | `--muted` | `#453d36` | `#bdab97` | Texto secundario            |
  | `--line`  | `#1a1511` | `#f6ecdf` | Bordes                      |
  | `--ok`    | `#17693a` | `#5fd38c` | Éxito                       |
  | `--warn`  | `#805200` | `#f5c04a` | Advertencia                 |
  | `--bad`   | `#ac1f18` | `#ff9d94` | Peligro                     |
  | `--info`  | `#1a5699` | `#8fc0ff` | Información                 |

- **Rasgos propios:** borde en zigzag bajo la barra superior, línea de corte punteada, código de barras
  Code 39 con el SKU debajo, y cifras grandes. Ningún adorno sin función.
- **Letra:** Barlow para el texto y Barlow Condensed para títulos y cifras, con licencia SIL OFL e
  incluidas en el build: el panel no pide fuentes a terceros.
- **Marca de la tienda:** el panel aplica `colors.primary` con `colors.on_primary`, `icons.logo`,
  `icons.favicon` y `display_name`. El color de la tienda aparece en la barra superior y en el botón
  principal. En oscuro, la barra usa ese color mezclado con negro y texto blanco. **Nunca indica un
  estado.**
- **Colores de estado fijos** (éxito, advertencia, peligro, información). No dependen de la tienda. Van
  sobre una tarjeta o sobre su propio fondo, nunca directo sobre el cartón, donde no cumplen AA.
- **Modo claro u oscuro:** la persona lo elige en "Mi cuenta", "Mis datos", donde se ve marcado el que
  está activo. Se guarda en ese navegador. Sin elección se usa el `scheme` de la tienda y, si es
  `system`, el del equipo.
- **Contraste** AA en los dos modos, también con el color de cada tienda.
- Los demás tokens de §3.1 (`accent`, `background`, `surface`, `text`, bordes, `radius`,
  `typography`) los define el tema en este sprint. Siguen en el contrato para cuando la tienda pueda
  personalizarlos.

Queda en el Product Backlog: forma y densidad, recetas de layout por tenant, cambios de apariencia en
vivo, matriz de pruebas visuales, el editor de apariencia para el administrador del tenant y guardar el
modo en la cuenta de cada persona (los dos últimos dependen del inicio de sesión, 4.11).

## 4. Estructura común

- **Barra superior** en el color de la tienda, fija al desplazarse en pantallas de 600 px o más:
  - Primera línea: logo y nombre de la tienda con su moneda, búsqueda por producto o SKU, que
    también abre una orden si se escribe su número completo, "Mi cuenta" y, a su lado, el carrito.
  - Segunda línea: las secciones (Catálogo y stock, Órdenes, Auditoría) y el indicador de conexión en
    vivo (§6).
- **Mi cuenta:** "Órdenes activas" y "Órdenes pasadas", que abren la lista con ese filtro y piden
  `orders:read_own`, y "Mis datos", con el modo de pantalla. Editar los datos se suma con el inicio de
  sesión.
- **Filtros:** en el catálogo, a la derecha de la lista; en ventanas angostas se abren con un botón. En
  órdenes son pocos y van sobre la lista, siempre a la vista.
- **Indicadores** arriba de cada lista: el catálogo muestra unidades libres, apartadas,
  productos con pocas unidades y sin stock.
- **Contenido:** ancho máximo 1480 px; en pantallas de menos de 760 px las tablas pasan a tarjetas
  apiladas.
- **Avisos breves (toast):** abajo a la derecha, 5 s, para confirmaciones ("Stock ajustado") y
  errores que no bloquean la vista.
- **Diálogos:** para confirmar acciones irreversibles (cancelar, retracto) y para formularios cortos
  (ajustar stock, despachar).
- Cada pantalla tiene cuatro estados: **cargando** (esqueleto de la tabla, nunca pantalla en
  blanco), **con datos**, **vacío** (ilustración del tenant, texto y acción sugerida) y **error**
  (ilustración, `detail` traducido según §8 y botón "Reintentar").

### 4.1 Permisos

Las vistas preguntan por el permiso a un solo servicio del panel (4.1.1), nunca por el rol. **En este
sprint el servicio responde que sí a todo.** Cuando haya inicio de sesión (4.11) responderá según la
persona, sin cambiar las vistas:

- Un botón sin permiso **no se muestra**; no aparece deshabilitado. Deshabilitado significa que la
  acción es suya pero ahora no se puede, por ejemplo "Agregar" sin stock.
- El permiso se suma a las reglas de cada pantalla: "Despachar" pide el permiso y que la orden esté
  pagada.
- En una orden propia solo se muestran las acciones de cliente (permisos `_own`), aunque la persona
  también trabaje en la tienda. Se aplica cuando haya inicio de sesión.
- "Reintentar", "Usar N" y los botones de confirmar de un diálogo usan el permiso de la acción que
  repiten o completan. Copiar, filtrar, desplegar y reconectar no piden permiso.
- La búsqueda de la barra superior muestra solo resultados de las vistas permitidas.
- La línea de eventos con los contadores del día (4.9.2) pide `orders:read_timeline`. El simulador "Dos
  compradores, una chaqueta" pide `orders:create_own`, porque crea órdenes reales.
- Ocultar un botón es una ayuda, no la protección: la API rechaza igual la petición.

| Entrada de la barra superior | Permiso                           |
| ---------------------------- | --------------------------------- |
| Catálogo y stock             | `catalog:read`                    |
| Carrito                      | `carts:use_own`                   |
| Órdenes                      | `orders:read` o `orders:read_own` |
| Auditoría                    | `orders:read_timeline`            |

Abrir la ruta de una vista sin su permiso lleva a la primera vista permitida. Si no hay ninguna, como le
ocurre al administrador de plataforma, el panel muestra "Tu cuenta no tiene vistas en este panel".

## 5. Pantallas

### 5.1 Catálogo y stock (`/catalogo`)

Arriba, el resumen de la bodega, calculado con los productos: unidades libres, apartadas en órdenes,
productos con pocas unidades (umbral del tenant) y productos sin stock. "Reponer primero" muestra el
producto más urgente: uno agotado o, si no hay, uno con pocas unidades. El resumen se oculta durante una
búsqueda.

| Botón o dato                            | Permiso                                                                                                                        |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| Ver la vista                            | `catalog:read`                                                                                                                 |
| Resumen, unidades en bodega y apartadas | `stock:read`; sin él cada producto muestra la insignia de estado y "N disponibles", y la vista no se suscribe al canal `stock` |
| Agregar al carrito                      | `carts:use_own`                                                                                                                |
| Ajustar stock                           | `stock:adjust`                                                                                                                 |

Una tarjeta por producto, ordenadas por SKU. Toda la tarjeta abre la ficha:

| Parte     | Dato                                                                                                                                               |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| Producto  | Foto (`image` de audit-catalog, con su `alt`), `name` y `sku` como código de barras. Sin foto, o si no carga, la imagen genérica del panel         |
| Precio    | `price` con el formato de la tienda                                                                                                                |
| Estado    | Insignia con color, ícono y texto: "Con stock", "Pocas unidades" (`available` igual o menor al umbral del tenant) o "Sin stock" (`available` es 0) |
| Stock     | `available` en grande y al lado "libres, N apartadas". `reserved` son órdenes pendientes de pago o pagadas por despachar                           |
| Atributos | etiquetas `nombre: valor` de audit-catalog (hasta 3; si hay más, 2 y "+N"), sin `categoria`, `marca` ni `descripcion`                              |
| Acciones  | "Agregar" y "Ajustar stock"; la ficha tiene las mismas                                                                                             |

- **Ficha:** diálogo con la foto grande, `descripcion`, categoría, marca, todos los atributos, lo
  disponible, lo apartado y lo que hay en bodega.
- **Búsqueda:** se escribe en la barra superior y queda en la dirección (`/catalogo?q=…`). Encuentra los
  productos que tienen todas las palabras en el nombre o el SKU, sin distinguir mayúsculas ni tildes.
- **Filtros:** disponibilidad (todos, disponibles, pocas unidades, sin stock), categoría, marca y rango de
  precio. Se aplican en el navegador sobre los productos cargados. Categoría y marca salen de los
  atributos `categoria` y `marca`; si ningún producto los tiene, ese filtro no aparece. Dentro de un
  grupo se suman; entre grupos se combinan. El precio se escribe con el formato de la tienda
  (`89.990` en es-CL).
- **"Primero lo que falta":** pone los agotados, después los que tienen pocas unidades y luego el resto.

Las dos APIs se combinan así: `/products` (sin paginar) da los productos; los atributos se piden a
`/catalog/products` página a página (`limit=100`, `next_after`) y se unen por `sku`. Un producto sin
documento en el catálogo muestra "Sin atributos" y la imagen genérica. Si audit-catalog responde 503, cada tarjeta
muestra "Atributos no disponibles" con la imagen genérica y arriba aparece un aviso con "Reintentar"; el resto de la tarjeta
se mantiene.

- **Ajustar stock:** diálogo con el stock actual, un campo de cambio positivo o negativo (no se
  acepta 0) y la vista previa "En bodega pasará de 12 a 9". Llama a
  `POST /products/{sku}/stock-adjustments` y después vuelve a leer el stock. Si se intenta retirar más
  de lo disponible (dejar en bodega menos de lo apartado), la API responde 409
  `InsufficientStockError`: el diálogo queda abierto con el mensaje de esta pantalla en §8 y el campo
  marcado. La vista previa ya advierte antes de enviar cuando el cambio supera lo disponible.
  Cada ajuste lleva su `Idempotency-Key`. Si no se conoce el resultado (§8), el diálogo conserva la
  cantidad sin dejar cambiarla y "Guardar ajuste" repite el mismo envío con la misma clave: la API no lo
  aplica dos veces. Vale también al cerrar y volver a abrir el diálogo o al salir de la vista y volver,
  pero no al recargar la página. Mientras tanto muestra lo que hay en bodega sin anticipar el resultado,
  porque el ajuste puede estar ya sumado. Si ya estaba guardado, avisa "El ajuste ya estaba guardado y
  no se repitió: Polera, 15 en bodega". Un rechazo del
  primer envío (4xx) libera el campo y el siguiente lleva otra clave; al repetir, solo lo liberan los
  rechazos propios del ajuste (§8).
- **En vivo:** un `StockAdjusted`, un `StockReserved` o un `StockReleased` actualizan la tarjeta sin
  recargar ni volver a leer; si cambió lo disponible, la cantidad se resalta con `accent` durante 2 s. Un
  aviso que llega durante una lectura por REST prevalece sobre esa lectura, que puede ser anterior. Al
  revés, un aviso atrasado puede mostrar por un momento una cantidad previa a la lectura: los avisos
  llegan en orden y el siguiente la corrige. Un `ProductPriceChanged` actualiza de la misma forma el
  precio: en la tarjeta se resalta aparte de la cantidad y se anuncia con el precio nuevo ("Polera:
  ahora cuesta $12.000"). La ficha abierta muestra el precio y el stock nuevos, sin resaltarlos. Un precio con una `position` menor que la del último recibido de ese
  producto se descarta.
- **Foto que no cargó:** se vuelve a pedir cuando se lee de nuevo audit-catalog (al reconectar o con
  "Reintentar"), no con cada aviso de stock, para que la imagen no parpadee.
- **Falla al actualizar:** si ya había productos, se mantienen con el aviso "los datos pueden ser antiguos"
  y "Reintentar"; con el catálogo vacío se muestra la pantalla de error.
- **Foco:** si una tarjeta cambia de lugar, lo conserva; si el control que lo tenía desaparece (un aviso
  resuelto, una tarjeta que ya no pasa el filtro), pasa al título de la vista.
- **Vacío:** "Todavía no hay productos en el catálogo" con `images.empty_catalog`.
- **Agregar al carrito:** botón en cada tarjeta y en la ficha; al pulsarlo pide la cantidad (1 por defecto,
  hasta `available` menos lo que ya está en el carrito). Deshabilitado si `available` es 0 ("Sin stock").
  Si no hay un carrito que sirva, lo crea. Si el guardado venció, arma otro con lo que tenía más lo agregado
  y lo avisa: "Tu carrito había vencido: lo armamos de nuevo con los precios de hoy". Con una compra del
  carrito sin resultado no agrega nada y lo explica. Si se pierde la respuesta, relee el carrito para saber
  si se agregó, y si tampoco puede leerlo lo dice: repetir a ciegas sumaría dos veces.

### 5.2 Carrito (`/carrito`)

| Botón                                                             | Permiso                               |
| ----------------------------------------------------------------- | ------------------------------------- |
| Ver la vista, cambiar la cantidad, Quitar, Armar un carrito nuevo | `carts:use_own`                       |
| Aceptar nuevo precio, Aplicar precio nuevo                        | `carts:use_own`                       |
| Comprar                                                           | `carts:use_own` y `orders:create_own` |

- Muestra productos, cantidades, subtotales, total y la cuenta regresiva del carrito
  ("Tu carrito vence en 1 h 42 min"), contada en el navegador desde `seconds_left` (lo calcula el
  servidor en cada respuesta del carrito) con el reloj monótono `performance.now()`, nunca con la
  hora del equipo. Se retoma con cada respuesta de la API, al recargar y al volver a la pestaña
  (`visibilitychange`), releyendo el carrito. Bajo 10 minutos aparece el aviso `warning`
  "Tu carrito está por vencer", que se repite bajo 1 minuto. Al llegar a 0 relee el carrito cada 5 s: que
  venció lo dice el servidor.
- **Cambio de precio** (`price_change` del ítem): aviso sobre el producto con el precio anterior y el
  nuevo, con estos textos exactos:
  - Subida: _"El precio de Polera subió de $10.000 a $12.000 desde que la agregaste. Acéptalo para
    continuar con la compra."_ y botón "Aceptar nuevo precio"
    (`POST /carts/{id}/items/{sku}/price-acceptance`).
  - Bajada: _"¡Buenas noticias! El precio de Polera bajó de $12.000 a $10.000."_ y botón "Aplicar
    precio nuevo" (mismo endpoint: la API exige aceptar también las bajadas antes de comprar).
  - Los dos botones envían el precio nuevo que muestra ese aviso, que es el `current_price` leído o el del
    último 409: `{"price": "12000"}` en la subida y `{"price": "10000"}` en la bajada.
    Nunca se relee el precio al hacer clic: se enviaría uno que el cliente no vio. Por lo mismo, el
    botón espera 1 s desde que el aviso aparece o cambia de precio.
  - **409 `CartPriceChangedError` al aceptar:** el precio volvió a cambiar y el carrito sigue igual. El
    aviso pasa a mostrar `changes[0].current_price`, con el texto y el botón que correspondan frente a
    `unit_price`, y aparece el toast "El precio volvió a cambiar. Revísalo antes de aceptarlo". El
    panel no acepta el precio nuevo por su cuenta. Si es igual a `unit_price`, relee el carrito y el
    aviso desaparece.
  - Mientras no se acepta, el subtotal y el total usan el precio que el cliente vio (`unit_price`); el
    precio actual aparece solo en el aviso. Agregar más unidades del producto no lo acepta: el aviso
    sigue hasta usar el botón.
  - `price_change` solo vale `UP`, `DOWN` o `null`: un producto nunca cambia de moneda.
- **Comprar** queda deshabilitado mientras `price_changes` sea `true`, con el texto de ayuda "Acepta
  los precios nuevos para continuar", y mientras haya un cambio del carrito sin terminar, aunque se haya
  pedido desde el catálogo: la orden saldría distinta de lo que se ve. El botón es `of-buy-button` (§7.1).
- **409 al comprar por cambio de precio:** la vista se queda en el carrito, marca los productos de
  `changes` con su aviso y muestra un toast "Algunos precios cambiaron. Revísalos antes de comprar".
- **410 carrito vencido:** la vista reemplaza el contenido por "Tu carrito venció por inactividad" y
  el botón "Armar un carrito nuevo". El 410 no devuelve los ítems, así que el panel guarda en el
  navegador una copia de los SKU y cantidades del último carrito leído y con ella crea el carrito
  nuevo, con los precios actuales.
- **Stock insuficiente al comprar (409 `InsufficientStockError`):** la respuesta no trae campos por
  producto, así que el panel vuelve a leer `GET /products/{sku}` de los productos del carrito y marca
  los que no alcanzan con el mismo aviso de stock y el botón "Usar N", que ajusta la
  cantidad. Si no queda ninguna: "Sin stock: pediste M y no quedan unidades." con el botón "Quitar".
- **409 `InvalidCartStateError`** (el carrito ya se compró, por ejemplo desde otra pestaña): "Este
  carrito ya se compró" con enlace a la orden (`order_id` de `GET /carts/{id}`). Se muestra al entrar aunque
  se haya comprado con la vista cerrada, y deja de mostrarse después de verlo. Si la compra terminó en esta
  pestaña, el cliente ya conoce el resultado y la vista empieza vacía.
- **Cambio de vista sin que el cliente haga nada** (venció, se compró en otra pestaña): se anuncia, y si el
  foco estaba en la vista pasa al título.
- **En vivo (3.9):** con el carrito abierto, el panel se suscribe al canal `cart` con sus SKU y
  vuelve a enviar la lista al agregar o quitar productos (`unsubscribe` al vaciarlo o comprarlo).
  `price_changed` hace releer el carrito, que muestra el aviso sin recargar: un aviso atrasado no puede
  pisar el precio vigente. `stock_changed` avisa "Solo quedan N unidades; pediste M" (o "Solo queda 1
  unidad; pediste M", o el texto de "Sin stock" si llega a 0) si `available` ya no alcanza para
  la cantidad del carrito; si alcanza, no muestra nada. También llega cuando otra persona compra o
  libera unidades, y con la compra propia. Por eso, antes de mostrar que no alcanza, el panel relee
  `GET /carts/{id}`: si el carrito ya se compró, muestra "Este carrito ya se compró" con enlace a la
  orden, también en una segunda pestaña. Es solo un aviso: el 409 del checkout sigue siendo
  necesario.
- **Vacío:** "Tu carrito está vacío" con `images.empty_cart` y enlace al catálogo.

### 5.3 Órdenes: lista (`/ordenes`)

| Botón                          | Permiso                                                      |
| ------------------------------ | ------------------------------------------------------------ |
| Ver la lista y abrir una orden | `orders:read` (todas) u `orders:read_own` (solo las propias) |
| Crear orden                    | `orders:create_own`                                          |

- Una tarjeta por orden: fotos de hasta tres productos, el nombre del primero ("Botas de trekking y 2
  más"), número corto (8 primeros caracteres, el completo al pasar el cursor), fecha de creación, estado
  (insignia de color, §5.5) con su plazo o motivo, y total. Si no se pueden leer los nombres se muestra el
  SKU, y sin foto, la imagen genérica.
- Al lado, el detalle (§5.5) de la orden elegida o, si no se eligió ninguna, de la primera. En ventanas de
  menos de 1080 px la elegida pasa sobre la lista. Elegir otra conserva la página y los filtros.
  "Actualizar" no cambia de orden mientras siga en la página, aunque haya otra más nueva arriba.
- **Plazo o motivo**, en la lista y en el detalle:

  | Estado                | Texto                                                                                                |
  | --------------------- | ---------------------------------------------------------------------------------------------------- |
  | Pendiente de pago     | "Pagar antes de las 18:40", o "Pagar antes del 31-12-2026, 00:10" si no es hoy                       |
  | Confirmando pago      | "Esperando la respuesta de la pasarela"                                                              |
  | Pagada, por despachar | "Lista para preparar"                                                                                |
  | En despacho           | Courier y número de seguimiento                                                                      |
  | Entregada             | "Retracto hasta el 22-12-2026, 23:59" o "El retracto venció el 22-12-2026"                           |
  | No entregada          | El motivo y "vuelve a la bodega"; si se perdió, "El courier perdió el paquete: reembolso solicitado" |
  | Devolución en camino  | "Retracto: falta recibir el producto"                                                                |
  | Devuelta              | "Por retracto", o el motivo de la entrega fallida, y "reembolso solicitado"                          |
  | Cancelada             | El motivo y "3 unidades volvieron al stock"                                                          |

- Filtros "Todas", "Activas" y "Pasadas" (entregadas, devueltas y canceladas), y uno por estado para quien
  tiene `orders:read`. Quedan en la dirección: `/ordenes?estado=IN_DISPATCH&estado=DELIVERED`.
- Páginas de 20, con `GET /orders?status=…&after=…`. Cada página trae
  en `next_after` el `after` de la siguiente, o `null` si no hay más. Las páginas no llevan número: para
  volver atrás, el panel recuerda los `after` que ya usó.
- Una orden nueva aparece al volver a pedir la primera página y no mueve las demás. "Actualizar" relee la
  página: en vivo solo cambia la orden del detalle, también en su tarjeta.
- **Vacío:** "Aún no hay órdenes" con `images.empty_orders` y botón "Crear orden".

### 5.4 Órdenes: creación (`/ordenes/nueva`)

Toda la vista, con "Agregar" y "Crear orden", pide `orders:create_own`.

- A un lado, el buscador por SKU o nombre, con el disponible y "Agregar" en cada producto (6 a la vez), hasta
  `effective_max_order_lines` productos distintos (por defecto 150, el tope de la plataforma). Al otro, la
  orden: cantidad, subtotal estimado y "Quitar" por línea, y el total estimado.
- **Idempotencia:** ver §7.1. El botón es `of-buy-button` con el texto "Crear orden". El formulario queda
  bloqueado mientras el resultado de un envío no se conozca; si se recarga la página, muestra las líneas
  ya enviadas (`Purchases.open`).
- **409 de stock insuficiente:** el formulario queda con los datos, se muestra el `detail` de la API
  ("Stock insuficiente para MUG-002: pedido 3, disponible 1") y el panel vuelve a leer
  `GET /products/{sku}` de cada línea para marcar en rojo las que no alcanzan y ofrecer "Usar N" con el
  disponible actual. El panel no interpreta el texto de `detail`.
- Éxito (201): navega al detalle con el toast "Orden creada. Págala antes de las 18:40". Si un reintento tardío
  devuelve una orden que ya cambió, el toast dice "La orden ya estaba creada: Cancelada".

### 5.5 Órdenes: detalle (`/ordenes/:id`)

- Cabecera: número de orden con botón "Copiar número", insignia de estado, total, y según el estado "Pagar antes de" (la hora
  de `pay_until` en hora del tenant, con la cuenta regresiva contada desde `seconds_left` como en
  §5.2; al llegar a 0 muestra "Venciendo…" hasta que llega `OrderCancelled` o la relectura) o
  "Retracto hasta", en hora del tenant. `retract_until` es la
  medianoche que cierra el último día del plazo: se muestra como ese último día ("Retracto hasta el
  22-12-2026, 23:59"), nunca como "23-12-2026 00:00".
- **`Idempotency-Key`** con que se creó la orden, bajo su número y con "Copiar clave". La API no la entrega:
  la recuerda el navegador que la creó, para sus últimas 100 órdenes. En otro equipo no se muestra.
- Líneas con foto, precio unitario congelado y subtotal; datos de pago (`payment_ref`), de despacho
  (`courier`, `tracking_number`) y motivo de cancelación cuando existan.
- **Avance:** indicador de pasos con las mismas etiquetas que las insignias: Pendiente de pago →
  Pagada, por despachar → En despacho → Entregada. El paso actual se marca (`aria-current="step"`);
  Cancelada, No entregada, Devolución en camino y Devuelta no muestran el indicador: basta su insignia y el
  motivo. La fecha de esos cambios está en la auditoría.
- Enlace "Ver auditoría" a la línea de tiempo.
- **Acciones según el estado:** solo se muestran las válidas y con permiso (segunda tabla).

| Estado                                      | Insignia                        | Acciones visibles                                                               |
| ------------------------------------------- | ------------------------------- | ------------------------------------------------------------------------------- |
| `PENDING_PAYMENT`                           | "Pendiente de pago", `warning`  | Pagar (solo mientras `seconds_left > 0`), Cancelar                              |
| `PENDING_PAYMENT` con `payment_in_progress` | "Confirmando pago", `info`      | — (no vence: se oculta la cuenta regresiva y se relee la orden cada 5 segundos) |
| `AWAITING_DISPATCH`                         | "Pagada, por despachar", `info` | Despachar, Cancelar                                                             |
| `IN_DISPATCH`                               | "En despacho", `info`           | Marcar entregada, Registrar entrega fallida                                     |
| `DELIVERY_FAILED`                           | "No entregada", `danger`        | Recibir devolución, Registrar pérdida (solo si el motivo no es `LOST`)          |
| `DELIVERED`                                 | "Entregada", `success`          | Retracto (solo mientras `now < retract_until`)                                  |
| `RETURN_PENDING`                            | "Devolución en camino", `info`  | Recibir devolución                                                              |
| `RETURNED`                                  | "Devuelta", neutra              | —                                                                               |
| `CANCELLED`                                 | "Cancelada", `danger`           | —                                                                               |

| Botón                                        | Permiso                               |
| -------------------------------------------- | ------------------------------------- |
| Ver la orden                                 | `orders:read` u `orders:read_own`     |
| Ver auditoría                                | `orders:read_timeline`                |
| Pagar, Aprobar pago, Rechazar pago           | `orders:pay_own`                      |
| Cancelar                                     | `orders:cancel` u `orders:cancel_own` |
| Despachar                                    | `orders:dispatch`                     |
| Marcar entregada                             | `orders:deliver`                      |
| Registrar entrega fallida, Registrar pérdida | `orders:fail_delivery`                |
| Recibir devolución                           | `orders:receive_return`               |
| Retracto                                     | `orders:retract_own`                  |

- **Pagar:** crea la transacción (`POST /orders/{id}/payment-transactions`) y abre la pasarela
  simulada: diálogo "Pasarela de pago de prueba" con el monto que entregó esa respuesta, "Aprobar
  pago" y "Rechazar pago". La elección se envía a la `url` de la transacción (`{token, approve}`) y
  después se confirma con `POST /orders/{id}/payment` (`{token}`). Cerrar el diálogo sin elegir no
  cobra nada y "Pagar" crea otra transacción. Resultado `ACCEPTED` (200): toast "Pago aprobado".
  `REJECTED` (200): la orden pasa a Cancelada con "Pago rechazado". Si falla la red, "Reintentar" repite la
  misma transacción con la misma elección: no se cobra dos veces.
- **Cancelar:** diálogo de confirmación con las unidades que vuelven al stock y el motivo (Cliente /
  Tienda). Al terminar avisa "Orden cancelada: 3 unidades volvieron al stock". Elegir el motivo pide
  `orders:cancel`; quien solo tiene `orders:cancel_own` no ve el selector y se envía `CUSTOMER`. Si
  estaba pagada: "Se solicitará el reembolso del pago".
- **Despachar:** diálogo con courier y número de seguimiento (máximo 80 caracteres cada uno).
- **Registrar entrega fallida** (`POST /orders/{id}/fail-delivery`): diálogo con el motivo, `LOST`
  "El courier perdió el paquete", `REFUSED` "El cliente lo rechazó" o `UNREACHABLE` "No se encontró al
  cliente", y el aviso "Úsalo solo si el courier ya no hará más intentos". Con `LOST` agrega "Se
  solicitará el reembolso"; con los demás, "El reembolso se solicita cuando el paquete vuelva a la
  bodega". La orden muestra después ese motivo.
- **Registrar pérdida:** el paquete se perdió en el viaje de vuelta. Misma ruta con `LOST` y
  confirmación "Se solicitará el reembolso".
- **Retracto:** confirmación "Debes devolver el producto. El reembolso se solicita cuando la bodega lo
  reciba y lo revise".
- **Recibir devolución** (`POST /orders/{id}/receive-return`): confirmación "La orden se marcará como
  devuelta, sus unidades vuelven al stock y se solicitará el reembolso". Si el motivo es `LOST`, omite
  el reembolso, que ya se solicitó.
- Motivos de cancelación mostrados: `PAYMENT_REJECTED` "Pago rechazado", `PAYMENT_EXPIRED` "No se
  pagó a tiempo", `CUSTOMER` "Cancelada por el cliente", `STORE` "Cancelada por la tienda".
- **En vivo:** suscrito al canal de la orden; un cambio de estado (por ejemplo, vencimiento por falta
  de pago) actualiza la cabecera y las acciones sin recargar y muestra un toast.
- **409 `InvalidOrderTransitionError`** (otra pestaña ya la canceló): toast "La orden cambió
  mientras la veías" y recarga del detalle.
  Si pasó al pagar, el panel relee la orden y dice por qué:
  - El plazo terminó: "Se acabó el tiempo para pagar. No se te cobró nada".
  - Tiene `payment_ref`: "Esta orden ya tenía un pago registrado".
  - No se pudo releer, u otro pago está en curso: "No sabemos si el pago anterior se completó. Revisa la
    orden antes de volver a pagar".
  - Los demás casos: "La orden ya no se puede pagar. No se te cobró nada".
- **409 `PaymentInProgressError`** (al pagar o cancelar mientras otro pago de la orden espera la
  respuesta de la pasarela): toast "Estamos confirmando un pago de esta orden. Espera unos segundos"
  y recarga del detalle. Mientras tanto la orden no vence.
- **409 `PaymentConflictError`** (la transacción es de otra orden o ya se aprobó o rechazó): "Este
  pago no corresponde a la orden o ya fue registrado" y recarga del detalle.
- **409 `PaymentNotCompletedError`** (la transacción venció antes de confirmarse, o el cliente no
  eligió en la pasarela): "No se completó el pago y no se cobró nada. Vuelve a pagar" y cierre del
  diálogo.
- **503 `PaymentGatewayUnavailableError`**: "La pasarela no responde. Intenta de nuevo en unos
  segundos"; el diálogo queda abierto y "Reintentar" repite el mismo paso, que es seguro.

### 5.6 Línea de tiempo de auditoría (`/auditoria` y `/ordenes/:id/auditoria`)

Las dos rutas, con "Ver detalle", piden `orders:read_timeline`.

- `/auditoria` (entrada "Auditoría" de la barra superior) muestra un buscador por número de orden completo,
  con guiones o sin ellos, y las 8 órdenes más recientes de la tienda (piden `orders:read` u
  `orders:read_own`); elegir una navega a `/ordenes/:id/auditoria`. Si el texto no es un número completo, lo
  dice bajo el campo sin salir de la vista.

- Lista vertical en el orden en que entrega audit-catalog (por `position`), un evento por nodo, en dos capas:
  - **Para el operador:** ícono, nombre legible, cuánto pasó desde el evento anterior ("5 min después") y
    una frase con los datos del evento.
  - **Evento técnico:** debajo, su `event_type` y la fecha y hora con segundos, en la zona del tenant. "Ver
    detalle" despliega el JSON completo, con `event_id` y `correlation_id`.
- Nombres y frases:

  | Evento                | Nombre                 | Frase                                                                           |
  | --------------------- | ---------------------- | ------------------------------------------------------------------------------- |
  | `OrderCreated`        | "Orden creada"         | "Unidades apartadas: 1 × Botas, 2 × Tazón. Total: $20.000."                     |
  | `OrderPaid`           | "Pago aprobado"        | "La pasarela confirmó $20.000. Pago {referencia}."                              |
  | `OrderDispatched`     | "Despachada"           | "Salió de la bodega con {courier}, seguimiento {número}."                       |
  | `OrderDelivered`      | "Entregada"            | "Plazo de retracto: hasta el 09-01-2027, 23:59."                                |
  | `OrderRetracted`      | "Retracto aceptado"    | "El cliente debe devolver el producto."                                         |
  | `OrderDeliveryFailed` | "No se pudo entregar"  | El motivo (§5.5)                                                                |
  | `OrderReturned`       | "Devolución recibida"  | "3 unidades volvieron al stock: 1 × Botas, 2 × Tazón."                          |
  | `OrderCancelled`      | "Cancelada"            | El motivo (§5.5) y las unidades que volvieron al stock                          |
  | `RefundRequested`     | "Reembolso solicitado" | "Hay que devolver $20.000. Motivo: …" (retracto, entrega fallida o cancelación) |

  Un tipo que el panel no conoce se muestra con su `event_type` como nombre, y un evento al que le falta un
  dato, sin frase: el JSON siempre está.

- **Resumen de la orden** al lado: fotos, total, estado, tiempo entre el primer y el último evento y "Ver la
  orden". Sale de orders-inventory: si no responde, no se muestra y la línea de tiempo se ve igual, con el
  SKU en lugar del nombre.
- **En vivo:** cada aviso del canal de la orden vuelve a leer la línea de tiempo por REST, donde el evento ya
  está guardado. Los nuevos aparecen al final con una animación breve y se anuncian a los lectores de
  pantalla ("Nuevo evento: Pago aprobado"). Si esa lectura falla, los eventos visibles se mantienen con el
  aviso "No pudimos actualizar la línea de tiempo: puede faltar lo último" y "Reintentar". Si el canal se
  cierra, lo dice ("Los eventos nuevos de esta orden no llegan en vivo") y ofrece "Volver a conectar".
  Mientras la orden tiene un pago en curso, su resumen se relee cada 5 s: un pago que no se cobra no emite
  eventos.
- **404:** `images.empty_timeline` y "Aún no hay eventos de esta orden. Si la acabas de crear, aparecerán en unos segundos" (la
  auditoría no distingue una orden inexistente de una cuyos eventos no llegan). La suscripción en
  vivo a esa orden responde `order_not_found` por el mismo motivo: el panel la reintenta a los 1, 2
  y 4 s y, cuando recibe `subscribed`, vuelve a leer la línea de tiempo por REST (el evento que hizo
  existir a la orden ya pasó y no llega por la conexión en vivo). Si el tercer reintento también
  falla, la vista queda en este estado con "Reintentar", que vuelve a leer y a suscribirse.
- **503:** "La auditoría no está disponible en este momento" con "Reintentar"; el detalle de la orden
  sigue funcionando.

## 6. Conexión en vivo

El panel mantiene una conexión WebSocket con audit-catalog (`/ws`; protocolo en
[`docs/live-protocol.md`](live-protocol.md): protocolo en la 3.8, reanudación y carrito en la 3.9). Cada vista se
suscribe a lo que muestra: el catálogo al canal de stock, el detalle y la auditoría al canal de la
orden, el carrito a los SKU de sus productos (3.9).

| Estado           | Indicador en la barra superior                         | Comportamiento                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| ---------------- | ------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Conectado**    | punto relleno y "En vivo"                              | Los cambios llegan solos.                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| **Reconectando** | punto con contorno, animado, y "Reconectando…"         | Reintenta con espera creciente (1, 2, 4, 8, 16 y 30 s, con variación aleatoria), que vuelve a empezar cuando una conexión dura al menos 15 s. Los datos visibles se mantienen. Al volver, el panel envía `resume` con el último `event_id` recibido, el canal por el que llegó y sus suscripciones (sin `event_id`, se suscribe y lee por REST), y recupera lo perdido sin recargar. Si la respuesta trae `complete: false`, cada vista recarga su dato por REST (ya suscrita). |
| **Sin conexión** | punto tachado y "Sin conexión"; el banner usa `danger` | Tras 6 intentos fallidos (cuenta también una conexión que dura menos de 15 s) o si el navegador está offline. Banner bajo la barra: "No recibimos cambios en vivo. Los datos pueden estar desactualizados." con "Reintentar ahora". El panel sigue probando solo cada 30 s, y de inmediato al volver la red o la pestaña.                                                                                                                                                       |

- Al lado se lee la hora del último evento recibido, en ventanas de 600 px o más. El indicador es un
  botón: al pulsarlo sin conexión, reintenta.
- Sin conexión en vivo el panel sigue funcionando por REST; cada acción del usuario vuelve a leer
  el dato que muestra.
- Al volver a "Conectado" desde "Sin conexión", la vista recarga su dato por REST además de
  reanudar, para no depender de que el servidor conserve todos los eventos perdidos.
- El heartbeat (`ping` cada 15 s, `pong`) es transparente para el usuario; solo un `pong`
  faltante pasa a "Reconectando". El servidor cierra con 4408 una conexión que no envía nada en
  90 s, y con 4429 a un cliente que no lee sus eventos; ambos cierres se tratan como una caída.
- Al quedar activa una suscripción nueva, la vista vuelve a leer su dato por REST: un cambio ocurrido
  entre su primera lectura y la suscripción no llegaría por ningún lado.

## 7. Flujos

### 7.1 Crear orden sin duplicados

Vale para crear una orden y para comprar el carrito. Lo resuelven `Purchases` (`@orderflow/api`) y
`of-buy-button` (`@orderflow/ui`); las pantallas no envían la compra por su cuenta.

1. El panel genera una `Idempotency-Key` con `newIdempotencyKey()` por cada intención de compra, al
   pulsar el botón. Todos los envíos de esa compra llevan la misma clave y los mismos datos.
2. Con el primer clic el botón se bloquea y dice "Procesando compra…". Los clics siguientes no envían
   nada. Al crearse la orden se abre su detalle.
3. Mientras no se conozca el resultado, el panel repite la compra en silencio, hasta 4 envíos en total.
   Si el servidor ya había creado la orden, responde esa misma orden con `Idempotent-Replayed: true`.

   | Respuesta                              | Espera antes de repetir                                          |
   | -------------------------------------- | ---------------------------------------------------------------- |
   | 409 `IdempotencyKeyInProgressError`    | Lo que indica `Retry-After` (10 s como máximo). Nunca se muestra |
   | Corte de red, 15 s sin respuesta o 5xx | 1, 2 y 4 s                                                       |

4. Tras el cuarto envío sin respuesta definitiva se lee "Tu compra se está procesando, revisa tus
   órdenes", con enlace a la lista y el botón "Reintentar", que repite la misma compra con la misma
   clave. La pantalla no deja editar los datos. La clave y los datos se guardan en la pestaña
   (`sessionStorage`) desde el primer envío: tras recargar la página se ve este mismo mensaje.
5. Una respuesta definitiva termina la compra y muestra su mensaje (§8). Nada quedó guardado, así que el
   próximo clic es otra compra, con otra clave. Es definitiva:
   - en cualquier envío, un rechazo propio de la compra: los demás 409 de §8, el 410, los 404 de producto
     y carrito, el 400 de la clave y los 422 (salvo el del paso 6);
   - solo en el primer envío, cualquier otro 4xx y el 503 `ServiceUnavailable`. Al repetir, un 403 o un
     429 no dicen qué pasó con el envío anterior, y se tratan como una respuesta desconocida.
6. 422 `IdempotencyKeyReusedError` significa que **ya existe** una orden con esa clave y otro
   cuerpo: no se reintenta y la compra termina. Se avisa "Ya se creó una orden con este envío;
   revisa tus órdenes antes de crear otra" con enlace a la lista, y se registra en consola.

### 7.2 Del carrito a la orden

Catálogo → agregar al carrito → carrito (aceptar precios si cambiaron) → "Comprar" envía
`POST /carts/{id}/checkout` con `Idempotency-Key` (mismas reglas que §7.1; la pantalla del carrito
queda bloqueada mientras el resultado no se conozca) → detalle de la orden
creada en "Pendiente de pago" → Pagar.

### 7.3 Ciclo de vida de la orden

Pendiente de pago → (pago) Pagada, por despachar → (despacho) En despacho → (entrega) Entregada →
(retracto dentro del plazo) Devolución en camino → (llega a la bodega) Devuelta. Si el courier no logra
entregarla: En despacho → No entregada → (si el paquete vuelve) Devuelta. Desde Pendiente de pago y
Pagada, por despachar se puede cancelar; sin pago dentro del plazo la orden se cancela sola ("No se pagó a tiempo").

## 8. Errores y mensajes

Todas las respuestas de error traen `{error, detail}`. El panel decide el mensaje por el código
HTTP, el campo `error` y la pantalla. Muestra `detail` solo donde la tabla lo indica y nunca
interpreta su texto. Los `detail` del dominio vienen en español, pero no todos: los 422 de
validación del esquema traen mensajes en inglés y algunos `detail` llevan fechas ISO en UTC
(`CartExpiredError`, `RetractPeriodExpiredError`). En esos casos el panel usa su propio mensaje y
formatea las fechas en la zona del tenant con los datos que ya tiene.

| Código             | `error`                                                           | Dónde                               | Mensaje al usuario                                                                                                                                                               |
| ------------------ | ----------------------------------------------------------------- | ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 400                | `InvalidIdempotencyKeyError`                                      | Crear orden, comprar                | Error del panel (la clave la genera el panel): se registra en consola y se muestra "No pudimos enviar la orden"; la API no guardó nada, así que el próximo clic lleva otra clave |
| 404                | `ProductNotFoundError`, `OrderNotFoundError`, `CartNotFoundError` | Detalles                            | "No encontramos {producto/orden/carrito}" con enlace a la lista                                                                                                                  |
| 404                | (timeline)                                                        | Auditoría                           | Ver §5.6                                                                                                                                                                         |
| 409                | `InsufficientStockError`                                          | Crear orden, comprar                | `detail` + relectura de stock y botón "Usar N" (§5.4, §5.2)                                                                                                                      |
| 409                | `InsufficientStockError`                                          | Ajustar stock                       | "No puedes retirar más unidades de las disponibles; el resto está apartado en órdenes"                                                                                           |
| 409                | `InvalidStockOperationError`                                      | Ajustar stock                       | "No se pudo aplicar el ajuste" y recarga del producto                                                                                                                            |
| 409                | `IdempotencyKeyInProgressError`                                   | Ajustar stock                       | El mismo de la fila siguiente: el primer envío sigue en curso y se repite con la misma clave                                                                                     |
| sin respuesta, 5xx | —                                                                 | Ajustar stock                       | "No sabemos si el ajuste se guardó. Guárdalo de nuevo: no se aplicará dos veces" y recarga del stock                                                                             |
| 409                | `InvalidCartStateError`                                           | Carrito                             | "Este carrito ya se compró" (§5.2)                                                                                                                                               |
| 409                | `IdempotencyKeyInProgressError`                                   | Crear orden, comprar                | Ninguno: se espera `Retry-After` y se repite con la misma clave (§7.1 paso 3)                                                                                                    |
| sin respuesta, 5xx | —                                                                 | Crear orden, comprar                | Ninguno mientras se repite; después "Tu compra se está procesando, revisa tus órdenes" (§7.1 paso 4)                                                                             |
| 422                | `InvalidCartError`                                                | Comprar                             | "Tu carrito está vacío"                                                                                                                                                          |
| 409                | `CartPriceChangedError`                                           | Comprar                             | Ver §5.2; usa `changes`                                                                                                                                                          |
| 409                | `CartPriceChangedError`                                           | Aceptar precio                      | "El precio volvió a cambiar. Revísalo antes de aceptarlo" y el aviso con el precio actual (§5.2)                                                                                 |
| 409                | `InvalidOrderTransitionError`                                     | Acciones de orden                   | "La orden cambió mientras la veías" y recarga                                                                                                                                    |
| 409                | `PaymentInProgressError`                                          | Pagar, cancelar                     | "Estamos confirmando un pago de esta orden. Espera unos segundos"                                                                                                                |
| 409                | `PaymentConflictError`                                            | Pagar                               | "Este pago no corresponde a la orden o ya fue registrado"                                                                                                                        |
| 502                | `PaymentMismatchError`                                            | Pagar                               | "No pudimos confirmar tu pago. Lo estamos revisando; no vuelvas a pagar"                                                                                                         |
| 409                | `PaymentNotCompletedError`                                        | Pagar                               | "No se completó el pago y no se cobró nada. Vuelve a pagar"                                                                                                                      |
| 503                | `PaymentGatewayUnavailableError`                                  | Pagar                               | "La pasarela no responde. Intenta de nuevo en unos segundos"                                                                                                                     |
| 409                | `RetractPeriodExpiredError`                                       | Retracto                            | "El plazo de retracto venció el {último día}" (fecha desde `retract_until`, §5.5)                                                                                                |
| 409                | `ProductAlreadyExistsError`                                       | (alta de producto, fuera del panel) | —                                                                                                                                                                                |
| 410                | `CartExpiredError`                                                | Carrito                             | Ver §5.2                                                                                                                                                                         |
| 422                | `IdempotencyKeyReusedError`                                       | Crear orden, comprar                | Ver §7.1 paso 6                                                                                                                                                                  |
| 422                | otros del dominio                                                 | Formularios                         | `detail` bajo el campo o arriba del formulario                                                                                                                                   |
| 422                | `InvalidRequestError`                                             | Formularios                         | "Revisa los datos ingresados" (el panel valida antes de enviar)                                                                                                                  |
| 500                | —                                                                 | orders-inventory                    | "No pudimos completar la operación. Intenta de nuevo en unos segundos."                                                                                                          |
| 503                | `ServiceUnavailable`                                              | orders-inventory                    | La tienda aún no está configurada (falta crear el tenant): "La tienda todavía no está disponible."                                                                               |
| 503                | —                                                                 | audit-catalog                       | Atributos: "Atributos no disponibles" en la tarjeta; auditoría: §5.6                                                                                                             |
| sin respuesta      | —                                                                 | cualquiera                          | "No hay conexión con el servidor" + Reintentar                                                                                                                                   |

Ningún mensaje muestra trazas, nombres de hosts ni el JSON crudo de la respuesta.

## 9. Accesibilidad

- Contraste AA (§3.1); el foco de teclado es siempre visible (contorno de 3 px: el color
  del texto sobre superficies, `on_primary` en la barra superior).
- El estado nunca se comunica solo por color: insignias y el indicador de conexión llevan texto.
- Los cambios en vivo y los toasts se anuncian con `aria-live="polite"`; los errores de formulario
  con `aria-live="assertive"` y quedan asociados a su campo.
- Las cuentas regresivas no se anuncian cada segundo: solo al cruzar 10 min y 1 min.
- Todo es operable con teclado; los diálogos atrapan el foco y se cierran con Escape.

## 10. Pendientes

| Pendiente                                                                                                                | Dónde se resuelve  |
| ------------------------------------------------------------------------------------------------------------------------ | ------------------ |
| Protocolo `/ws`, reanudación y avisos del carrito                                                                        | 3.8 y 3.9          |
| Resolución del tenant actual                                                                                             | 4.11               |
| Exigir los permisos de [`docs/roles-and-permissions.md`](roles-and-permissions.md) y mostrar a cada persona solo lo suyo | Con la 4.11        |
| Tienda para clientes con el tenant por dominio y selector de tenant para el administrador de plataforma                  | Va a planificación |
| Avisar cuando el color de la tienda sea poco legible                                                                     | 4.12               |
