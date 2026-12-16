# Especificación de UI · panel de OrderFlow

Esta especificación define qué muestra el panel Angular del Sprint 4, de dónde saca cada dato, cómo
se comporta ante errores y cómo cambia su aspecto según el tenant. Las tareas 4.1 a 4.4 y 4.9 se
construyen contra este documento; cualquier cambio de pantalla o de texto se hace primero aquí.

- **Pantallas en Figma:** _enlace pendiente_ (se agrega al conectar el archivo).
- **Wireframe navegable:** [`docs/ui/wireframe.html`](ui/wireframe.html), abrir en el navegador; el
  selector de arriba cambia de tenant y de estado de conexión.
- **Tokens de marca de ejemplo:** [`docs/ui/brand-tokens.example.json`](ui/brand-tokens.example.json).

## 1. Alcance

| Vista | Ruta | Tarea | Fuente de datos |
|---|---|---|---|
| Catálogo y stock | `/catalogo` | 4.2 | orders-inventory `/products` (precio, stock) + audit-catalog `/catalog/products` (atributos) |
| Carrito | `/carrito` | 4.9 | orders-inventory `/carts` |
| Órdenes: lista, creación y detalle | `/ordenes`, `/ordenes/nueva`, `/ordenes/:id` | 4.3 | orders-inventory `/orders` |
| Línea de tiempo de auditoría | `/ordenes/:id/auditoria` | 4.4 | audit-catalog `/orders/{id}/timeline` |

Fuera de alcance: inicio de sesión (4.11), administración de tenants y edición de la marca (la marca
se lee, no se edita desde el panel).

### Reglas de origen de datos

- **Precio y stock vienen solo de orders-inventory.** El catálogo de audit-catalog aporta atributos
  dinámicos y nunca es fuente de precio ni de stock, aunque un atributo tenga un nombre parecido.
- Cada vista combina las dos APIs por `sku`. Si audit-catalog no responde, la vista se muestra igual
  sin atributos y con un aviso en la columna (ver §7); si orders-inventory no responde, la vista
  entera queda en estado de error, porque sin precio ni stock no hay nada confiable que mostrar.
- Las órdenes se modifican solo por REST con `Idempotency-Key` cuando el endpoint la pide. La
  conexión en vivo (§5) solo informa; nunca cambia datos.

## 2. Tenant: marca y políticas

Un tenant es un cliente de la plataforma con su propia marca y sus propias políticas. El panel
siempre trabaja dentro de un tenant.

- **Una sola moneda por tenant.** Todos los montos de la interfaz se muestran en esa moneda; el panel
  no ofrece selector de moneda ni convierte montos.
- **Zona horaria del tenant.** Todas las fechas y plazos (pagar antes de, retracto, vencimiento del
  carrito, línea de tiempo) se muestran en la zona horaria del tenant. La API entrega UTC; la
  conversión ocurre solo al mostrar. El tenant de demostración es chileno (`America/Santiago`): el
  criterio de la 4.3 "hora de Chile" se cumple como caso particular de esta regla.
- **Formatos según el `locale` del tenant.** Montos con los decimales de la moneda (CLP sin
  decimales: `$10.000`; USD con 2: `US$10.00`), fechas `16-12-2026 18:40`.
- **Plazos, envío y máximo de líneas por orden** son políticas del tenant (3.11); el panel los lee y
  no los fija en el código.
- **Cómo se resuelve el tenant actual queda abierto** hasta la 4.11 (autenticación). Hasta entonces
  el panel usa el tenant por defecto que también usa audit-catalog.

### 2.1 Tokens de marca (contrato para la 3.12)

La marca es un documento por tenant que audit-catalog guarda en MongoDB y expone por la API (3.12).
El panel lo lee al iniciar y lo aplica como variables CSS (`--of-color-primary`, etc.). Estos son
los nombres y tipos que la 3.12 debe exponer:

| Token | Tipo | Uso en la interfaz |
|---|---|---|
| `tenant_id` | texto | Identificador del tenant |
| `display_name` | texto | Nombre en la barra superior y en el título de la pestaña |
| `colors.primary` | color `#RRGGBB` | Barra superior, botón principal, enlaces |
| `colors.on_primary` | color | Texto e íconos sobre `primary` |
| `colors.accent` | color | Indicadores activos, foco, resaltado de cambios en vivo |
| `colors.background` | color | Fondo de la página |
| `colors.surface` | color | Tarjetas, tablas y diálogos |
| `colors.text` | color | Texto principal |
| `colors.text_muted` | color | Texto secundario |
| `colors.border` | color | Bordes y divisores |
| `colors.success` / `warning` / `danger` / `info` | color | Estados, avisos y errores (§7) |
| `icons.logo` | URL de imagen (SVG o PNG) | Logo de la barra superior, alto 32 px |
| `icons.favicon` | URL de imagen | Ícono de la pestaña |
| `icons.set` | `outlined` \| `rounded` \| `sharp` | Estilo del juego de íconos de la interfaz |
| `images.empty_catalog` | URL de imagen | Ilustración del catálogo vacío |
| `images.empty_orders` | URL de imagen | Ilustración de "aún no hay órdenes" |
| `images.empty_cart` | URL de imagen | Ilustración del carrito vacío |
| `images.error` | URL de imagen | Ilustración de los estados de error de página |
| `typography.font_family` | texto | Fuente principal; se cae a la fuente del sistema |
| `radius` | `none` \| `small` \| `medium` \| `large` | Redondeo de botones y tarjetas |

Reglas del contrato:

- Todos los tokens son opcionales; el que falte toma el valor de la **marca por defecto de
  OrderFlow**. Si la API de marca no responde, el panel arranca con la marca por defecto, sin error
  visible para el usuario (se registra en consola).
- Contraste mínimo WCAG AA: `text` sobre `background` y `surface`, `on_primary` sobre `primary` y el
  texto sobre `success`/`warning`/`danger`/`info` deben tener contraste ≥ 4,5:1; `accent` (foco y
  resaltados, no texto) ≥ 3:1 sobre `surface`. La 3.12 rechaza al
  guardar una marca que no lo cumpla; el panel no recalcula colores.
- Las imágenes son URLs `https` (o rutas del propio panel); no se aceptan `data:` ni SVG con
  scripts. Toda imagen lleva texto alternativo genérico (`"Logo de {display_name}"`).
- La moneda, la zona horaria y los plazos **no** son tokens de marca: son políticas (3.11).

## 3. Estructura común

- **Barra superior:** logo y nombre del tenant, navegación (Catálogo, Carrito, Órdenes) e indicador de
  conexión en vivo a la derecha (§5).
- **Contenido:** ancho máximo 1200 px; en pantallas de menos de 768 px las tablas pasan a tarjetas
  apiladas y la navegación a un menú.
- **Avisos breves (toast):** abajo a la derecha, 5 s, para confirmaciones ("Stock ajustado") y
  errores que no bloquean la vista.
- **Diálogos:** para confirmar acciones irreversibles (cancelar, retracto) y para formularios cortos
  (ajustar stock, despachar).
- Cada pantalla tiene cuatro estados: **cargando** (esqueleto de la tabla, nunca pantalla en
  blanco), **con datos**, **vacío** (ilustración del tenant, texto y acción sugerida) y **error**
  (ilustración, `detail` traducido según §7 y botón "Reintentar").

## 4. Pantallas

### 4.1 Catálogo y stock (`/catalogo`)

Tabla con una fila por producto, ordenada por SKU:

| Columna | Dato |
|---|---|
| SKU | `sku` |
| Producto | `name` |
| Precio | `price` con formato de la moneda del tenant |
| Disponible | `available` (lo que se puede vender), en negrita; rojo si es 0, ámbar si es ≤ 5 |
| Reservado | `reserved` (órdenes pendientes de pago) |
| En bodega | `on_hand` |
| Atributos | etiquetas `nombre: valor` de audit-catalog (máximo 3 y "+N"); la fila se expande para verlos todos |
| Acciones | "Ajustar stock" |

- **Ajustar stock:** diálogo con el stock actual, un campo de cambio positivo o negativo (no se
  acepta 0) y la vista previa "En bodega pasará de 12 a 9". Llama a
  `POST /products/{sku}/stock-adjustments`. Si el ajuste dejaría en bodega menos de lo reservado la API devuelve 409: el diálogo queda
  abierto con el mensaje del §7 y el campo marcado.
- **En vivo:** un `StockAdjusted`, una reserva o una liberación actualizan la fila sin recargar; la
  celda cambiada se resalta con `accent` durante 2 s. Un `ProductPriceChanged` actualiza el precio de
  la misma forma.
- **Vacío:** "Todavía no hay productos en el catálogo" con `images.empty_catalog`.
- **Agregar al carrito:** botón por fila con selector de cantidad; deshabilitado si `available` es 0
  ("Sin stock").

### 4.2 Carrito (`/carrito`)

- Muestra productos, cantidades, subtotales, total y la cuenta regresiva del carrito
  ("Tu carrito vence en 1 h 42 min"), calculada en el navegador desde `expires_at` y resincronizada
  con cada respuesta de la API o evento en vivo. Bajo 10 minutos la cuenta pasa a `warning`.
- **Cambio de precio** (`price_change` del ítem): aviso sobre el producto con el precio anterior y el
  nuevo, con estos textos exactos:
  - Subida: _"El precio de Polera subió de $10.000 a $12.000 desde que la agregaste. Acéptalo para
    continuar con la compra."_ y botón "Aceptar nuevo precio"
    (`POST /carts/{id}/items/{sku}/price-acceptance`).
  - Bajada: _"¡Buenas noticias! El precio de Polera bajó de $12.000 a $10.000."_ y botón "Aplicar
    precio nuevo" (mismo endpoint: la API exige aceptar también las bajadas antes de comprar).
  - Mientras no se acepta, el subtotal y el total usan el precio que el cliente vio (`unit_price`); el
    precio actual aparece solo en el aviso. `price_change = CURRENCY` no se muestra: desaparece con la
    regla de una sola moneda por tenant (3.10).
- **Comprar** queda deshabilitado mientras `price_changes` sea `true`, con el texto de ayuda "Acepta
  los precios nuevos para continuar".
- **409 al comprar por cambio de precio:** la vista se queda en el carrito, marca los productos de
  `changes` con su aviso y muestra un toast "Algunos precios cambiaron. Revísalos antes de comprar".
- **410 carrito vencido:** la vista reemplaza el contenido por "Tu carrito venció por inactividad" y
  el botón "Armar un carrito nuevo" (copia los productos a un carrito nuevo con los precios
  actuales).
- **Stock insuficiente al comprar (409):** el producto afectado muestra "Solo quedan N unidades" y un
  botón para ajustar la cantidad.
- **En vivo (3.9):** con el carrito abierto, `price_changed` muestra el aviso sin recargar y
  `stock_changed` avisa "Quedan N unidades; pediste M" si ya no alcanza.
- **Vacío:** "Tu carrito está vacío" con `images.empty_cart` y enlace al catálogo.

### 4.3 Órdenes: lista (`/ordenes`)

- Tabla: número corto de orden (8 primeros caracteres, el completo al pasar el cursor y con botón
  copiar), fecha de creación, estado (insignia de color, §4.5), total y "Pagar antes de" o "Retracto
  hasta" cuando aplique.
- Filtro por estado y paginación de 20.
- **Dependencia pendiente:** orders-inventory todavía no expone `GET /orders`. Hace falta una lista
  paginada con filtro por estado antes de construir esta pantalla (derivado a planificación).
- **Vacío:** "Aún no hay órdenes" con `images.empty_orders` y botón "Crear orden".

### 4.4 Órdenes: creación (`/ordenes/nueva`)

- Formulario de líneas: producto (buscador por SKU o nombre que muestra el disponible), cantidad y
  subtotal estimado; botón "Agregar línea" hasta el máximo de líneas del tenant (por defecto 150, el
  tope de la plataforma). Total estimado abajo.
- **Idempotencia** (flujo en §6.1): el panel genera la `Idempotency-Key` al abrir el formulario y la
  reutiliza en cada reintento del mismo envío. Si el usuario cambia una línea después de un intento
  fallido, se genera una clave nueva.
- **409 de stock insuficiente:** el formulario queda con los datos, la línea afectada en rojo y el
  mensaje "Stock insuficiente para MUG-002: pediste 3, quedan 1". Botón "Usar 1" que corrige la
  cantidad.
- Éxito (201): navega al detalle con el toast "Orden creada. Tienes hasta las 18:40 para pagar".

### 4.5 Órdenes: detalle (`/ordenes/:id`)

- Cabecera: número de orden, insignia de estado, total, y según el estado "Pagar antes de" (cuenta
  regresiva desde `pay_until`) o "Retracto hasta" (`retract_until`), en hora del tenant.
- Líneas con precio unitario congelado y subtotal; datos de pago (`payment_ref`), de despacho
  (`courier`, `tracking_number`) y motivo de cancelación cuando existan.
- Enlace "Ver auditoría" a la línea de tiempo.
- **Acciones según el estado:** solo se muestran las válidas.

| Estado | Insignia | Acciones visibles |
|---|---|---|
| `PENDING_PAYMENT` | "Pendiente de pago", `warning` | Pagar, Cancelar |
| `AWAITING_DISPATCH` | "Pagada, por despachar", `info` | Despachar, Cancelar |
| `IN_DISPATCH` | "En despacho", `info` | Marcar entregada |
| `DELIVERED` | "Entregada", `success` | Retracto (solo mientras `now < retract_until`) |
| `RETURNED` | "Devuelta", neutra | — |
| `CANCELLED` | "Cancelada", `danger` | — |

- **Pagar:** abre la pasarela simulada (diálogo "Pasarela de pago de prueba" con "Aprobar pago" y
  "Rechazar pago"). Resultado `ACCEPTED`: toast "Pago aprobado". `REJECTED`: la orden pasa a
  Cancelada con "Pago rechazado". `REFUND_REQUESTED`: aviso "El pago llegó tarde o duplicado; se
  solicitó su devolución" con el motivo.
- **Cancelar:** diálogo de confirmación con motivo (Cliente / Tienda). Si estaba pagada: "Se
  solicitará el reembolso del pago".
- **Despachar:** diálogo con courier y número de seguimiento (máximo 80 caracteres cada uno).
- **Retracto:** confirmación "La orden se marcará como devuelta y el stock vuelve a bodega".
- Motivos de cancelación mostrados: `PAYMENT_REJECTED` "Pago rechazado", `PAYMENT_EXPIRED` "No se
  pagó a tiempo", `CUSTOMER` "Cancelada por el cliente", `STORE` "Cancelada por la tienda".
- **En vivo:** suscrito al canal de la orden; un cambio de estado (por ejemplo, vencimiento por falta
  de pago) actualiza la cabecera y las acciones sin recargar y muestra un toast.
- **409 por transición inválida** (otra pestaña ya la canceló): toast "La orden cambió mientras la
  veías" y recarga del detalle.

### 4.6 Línea de tiempo de auditoría (`/ordenes/:id/auditoria`)

- Lista vertical en orden cronológico (por `position`), un evento por nodo: ícono y nombre legible,
  fecha y hora del tenant, resumen del payload y botón "Ver detalle" que despliega el JSON completo,
  `event_id` y `correlation_id`.
- Nombres: `OrderCreated` "Orden creada", `OrderPaid` "Pago aprobado", `OrderDispatched`
  "Despachada", `OrderDelivered` "Entregada", `OrderReturned` "Devuelta (retracto)",
  `OrderCancelled` "Cancelada", `RefundRequested` "Reembolso solicitado".
- **En vivo:** los eventos nuevos se agregan al final con una animación breve, sin recargar.
- **404:** "Aún no hay eventos de esta orden. Si la acabas de crear, aparecerán en unos segundos" (la
  auditoría no distingue una orden inexistente de una cuyos eventos no llegan). Con la conexión en
  vivo activa, el primer evento reemplaza este estado.
- **503:** "La auditoría no está disponible en este momento" con "Reintentar"; el detalle de la orden
  sigue funcionando.

## 5. Conexión en vivo

El panel mantiene una conexión WebSocket con audit-catalog (`/ws`, tareas 3.8 y 3.9; los nombres de
mensajes son los planificados en esas tareas). Cada vista se suscribe a lo que muestra: el catálogo
al canal de stock, el detalle y la auditoría al canal de la orden, el carrito a los SKU de sus
productos.

| Estado | Indicador en la barra superior | Comportamiento |
|---|---|---|
| **Conectado** | punto `success` y "En vivo" | Los cambios llegan solos. |
| **Reconectando** | punto `warning` animado y "Reconectando…" | Reintenta con espera creciente (1, 2, 4, 8, 16 y 30 s, con variación aleatoria). Al volver envía `resume` con el último `event_id` y recupera lo perdido (3.9). Los datos visibles se mantienen. |
| **Sin conexión** | punto `danger` y "Sin conexión" | Tras 6 intentos fallidos o si el navegador está offline. Banner bajo la barra: "No recibimos cambios en vivo. Los datos pueden estar desactualizados." con "Reintentar ahora". |

- El indicador es un botón: al pulsarlo muestra la hora del último evento recibido y, en
  "Sin conexión", reintenta.
- Sin conexión en vivo el panel sigue funcionando por REST; cada acción del usuario vuelve a leer
  el dato que muestra.
- Al volver a "Conectado" desde "Sin conexión", la vista recarga su dato por REST además de
  reanudar, para no depender de que el servidor conserve todos los eventos perdidos.
- El heartbeat (`ping`/`pong`) es transparente para el usuario; solo un `pong` faltante pasa a
  "Reconectando".

## 6. Flujos

### 6.1 Crear orden sin duplicados

1. Al abrir `/ordenes/nueva` el panel genera una `Idempotency-Key` (UUID v4).
2. "Crear orden" envía `POST /orders` con esa clave y deshabilita el botón ("Creando…").
3. Si la respuesta no llega (corte de red, timeout de 15 s o 5xx), el panel reintenta hasta 3 veces
   con **la misma clave y el mismo cuerpo**; la API devuelve la orden ya creada si el primer intento
   sí llegó. El usuario ve una sola orden.
4. Si el usuario cambia el formulario después de un error, el panel genera una clave nueva.
5. 422 con `IdempotencyKeyReusedError` (misma clave con otro cuerpo) es un error del panel, no del
   usuario: se genera una clave nueva, se avisa "Reintenta la creación" y se registra en consola.

### 6.2 Del carrito a la orden

Catálogo → agregar al carrito → carrito (aceptar precios si cambiaron) → "Comprar" envía
`POST /carts/{id}/checkout` con `Idempotency-Key` (mismo tratamiento que §6.1) → detalle de la orden
creada en "Pendiente de pago" → Pagar.

### 6.3 Ciclo de vida de la orden

Pendiente de pago → (pago) Pagada, por despachar → (despacho) En despacho → (entrega) Entregada →
(retracto dentro del plazo) Devuelta. Desde Pendiente de pago y Pagada, por despachar se puede
cancelar; sin pago dentro del plazo la orden se cancela sola ("No se pagó a tiempo").

## 7. Errores y mensajes

Todas las respuestas de error traen `{error, detail}`. El panel decide el mensaje por el código
HTTP y el campo `error`; muestra `detail` solo donde la tabla lo indica (viene en español desde la
API).

| Código | `error` | Dónde | Mensaje al usuario |
|---|---|---|---|
| 400 | `InvalidIdempotencyKeyError` | Crear orden, comprar | Error del panel: nueva clave y reintento automático una vez |
| 404 | `ProductNotFoundError`, `OrderNotFoundError`, `CartNotFoundError` | Detalles | "No encontramos {producto/orden/carrito}" con enlace a la lista |
| 404 | (timeline) | Auditoría | Ver §4.6 |
| 409 | `InsufficientStockError` | Crear orden, comprar | `detail` sobre la línea afectada + botón "Usar N" |
| 409 | `InvalidStockOperationError` | Ajustar stock | "No puedes dejar en bodega menos unidades que las reservadas por órdenes pendientes" |
| 409 | `CartPriceChangedError` | Comprar | Ver §4.2; usa `changes` |
| 409 | `InvalidOrderTransitionError`, `PaymentConflictError` | Acciones de orden | "La orden cambió mientras la veías" y recarga |
| 409 | `RetractPeriodExpiredError` | Retracto | "El plazo de retracto venció el {fecha}" |
| 409 | `ProductAlreadyExistsError` | (alta de producto, fuera del panel) | — |
| 410 | `CartExpiredError` | Carrito | Ver §4.2 |
| 422 | `IdempotencyKeyReusedError` | Crear orden, comprar | Ver §6.1 paso 5 |
| 422 | otros | Formularios | `detail` bajo el campo o arriba del formulario |
| 500 | — | orders-inventory | "No pudimos completar la operación. Intenta de nuevo en unos segundos." |
| 503 | — | audit-catalog | Atributos: "Atributos no disponibles" en la columna; auditoría: §4.6 |
| sin respuesta | — | cualquiera | "No hay conexión con el servidor" + Reintentar |

Ningún mensaje muestra trazas, nombres de hosts ni el JSON crudo de la respuesta.

## 8. Accesibilidad

- Contraste AA (§2.1); el foco de teclado es siempre visible (contorno `accent` de 2 px).
- El estado nunca se comunica solo por color: insignias y el indicador de conexión llevan texto.
- Los cambios en vivo y los toasts se anuncian con `aria-live="polite"`; los errores de formulario
  con `aria-live="assertive"` y quedan asociados a su campo.
- Las cuentas regresivas no se anuncian cada segundo: solo al cruzar 10 min y 1 min.
- Todo es operable con teclado; los diálogos atrapan el foco y se cierran con Escape.

## 9. Pendientes

| Pendiente | Dónde se resuelve |
|---|---|
| `GET /orders` con paginación y filtro por estado | Derivado a planificación |
| Endpoint de marca por tenant | 3.12 |
| Políticas por tenant (zona horaria, moneda, plazos, máximo de líneas) | 3.11 |
| Protocolo `/ws`, reanudación y avisos del carrito | 3.8 y 3.9 |
| Resolución del tenant actual | 4.11 |
