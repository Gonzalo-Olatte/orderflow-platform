# Roles y permisos

Define quién puede hacer cada cosa en OrderFlow. Lista todas las acciones de las dos APIs, de la
conexión en vivo y del panel, con el permiso que pide cada una y los roles que lo tienen. El permiso
de cada botón está en [`docs/ui-spec.md`](ui-spec.md) §5.

> **Estado en la v0.4.0: todos los permisos están habilitados.** Todavía no hay inicio de sesión, así
> que ningún servicio sabe quién hace la petición y ninguno la rechaza por permisos. El panel ya
> pregunta por el permiso de cada botón, y la respuesta siempre es sí. Se exigen cuando exista el
> inicio de sesión ([4.11](https://app.clickup.com/t/1dffe4jdmpf)), en las APIs y no solo en el panel
> ([tarea](https://app.clickup.com/t/1dffe4jg4a3)).

## Reglas

1. **Un permiso por acción.** Se escribe `recurso:accion`, en inglés y en minúsculas. El nombre no
   cambia una vez publicado: lo usan el panel, las APIs y la sesión del usuario.
2. **Un rol es un conjunto de permisos.** El código pregunta por el permiso, nunca por el rol. Crear
   un rol o cambiar lo que puede hacer no toca la lógica.
3. **Una persona puede tener varios roles y suma sus permisos.** No hay permisos que resten: si uno de
   sus roles permite la acción, puede hacerla. Por eso, un auditor que además recibe otro rol deja de
   ser solo observador.
4. **`_own` significa "solo lo suyo".** `orders:cancel_own` permite cancelar las órdenes propias;
   `orders:cancel`, las de cualquier cliente de la tienda. Ningún permiso alcanza a otra tienda, salvo
   los del administrador de plataforma.
5. **Lo que no está permitido se rechaza.** Una ruta, un canal o un botón nuevo agrega su fila aquí en
   el mismo PR.

El permiso responde "¿puede hacer esta acción?". Saber si la orden es suya y de qué tienda es son dos
comprobaciones aparte. Hoy las órdenes y los carritos no guardan a su dueño ni su tienda; se agrega
antes de exigir los permisos ([tarea](https://app.clickup.com/t/1dffe4jg4a2)).

## Matriz

✓ el rol tiene el permiso · — no lo tiene

| Permiso | Qué permite | Cliente | Operador de bodega | Atención al cliente | Encargado de catálogo | Administrador de la tienda | Auditor | Administrador de plataforma |
|---|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| **Compra** | | | | | | | | |
| `carts:use_own` | Armar su carrito y aceptar cambios de precio | ✓ | — | — | — | — | — | — |
| `orders:create_own` | Comprar: crear su orden | ✓ | — | — | — | — | — | — |
| `orders:read_own` | Ver sus órdenes | ✓ | — | — | — | — | — | — |
| `orders:pay_own` | Pagar su orden | ✓ | — | — | — | — | — | — |
| `orders:cancel_own` | Cancelar su orden antes del despacho | ✓ | — | — | — | — | — | — |
| `orders:retract_own` | Pedir el retracto de su orden | ✓ | — | — | — | — | — | — |
| **Órdenes de la tienda** | | | | | | | | |
| `orders:read` | Ver las órdenes de todos los clientes | — | ✓ | ✓ | — | ✓ | ✓ | — |
| `orders:read_timeline` | Ver la línea de tiempo de auditoría de una orden | — | — | ✓ | — | ✓ | ✓ | — |
| `orders:cancel` | Cancelar la orden de un cliente antes del despacho | — | — | ✓ | — | ✓ | — | — |
| `orders:dispatch` | Despachar con un courier | — | ✓ | — | — | ✓ | — | — |
| `orders:deliver` | Marcar entregada | — | ✓ | — | — | ✓ | — | — |
| `orders:fail_delivery` | Registrar una entrega fallida o un paquete perdido | — | ✓ | — | — | ✓ | — | — |
| `orders:receive_return` | Recibir una devolución en la bodega | — | ✓ | — | — | ✓ | — | — |
| **Catálogo y stock** | | | | | | | | |
| `catalog:read` | Ver productos: nombre, precio, disponibles y atributos | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | — |
| `stock:read` | Ver además las unidades en bodega y las reservadas | — | ✓ | ✓ | ✓ | ✓ | ✓ | — |
| `stock:adjust` | Sumar o restar unidades en bodega | — | ✓ | — | — | ✓ | — | — |
| `products:create` | Dar de alta un producto | — | — | — | ✓ | ✓ | — | — |
| `products:change_price` | Cambiar el precio | — | — | — | ✓ | ✓ | — | — |
| `products:edit_details` | Editar la ficha: atributos e imagen | — | — | — | ✓ | ✓ | — | — |
| `products:delete_details` | Borrar la ficha completa | — | — | — | ✓ | ✓ | — | — |
| **Tienda** | | | | | | | | |
| `store:read` | Ver la moneda y las políticas de la tienda | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `store:edit_policies` | Cambiar las políticas: plazos, couriers, zona horaria | — | — | — | — | ✓ | — | ✓ |
| `store:edit_brand` | Cambiar la marca: colores, logo, imágenes | — | — | — | — | ✓ | — | ✓ |
| `users:read` | Ver los usuarios y sus roles | — | — | — | — | ✓ | ✓ | — |
| `users:assign_roles` | Asignar y quitar roles | — | — | — | — | ✓ | — | — |
| `activity:read` | Ver qué hizo cada administrador | — | — | — | — | — | ✓ | — |
| **Plataforma** | | | | | | | | |
| `stores:create` | Crear una tienda | — | — | — | — | — | — | ✓ |

- **El administrador de la tienda no compra con ese rol.** Reúne todo lo del lado de la tienda; si
  también es cliente, suma el rol Cliente.
- **El administrador de plataforma no ve las órdenes ni los clientes de las tiendas.** Las crea y las
  configura.
- **Nadie entrega un rol que supera al suyo:** el administrador de una tienda no puede asignar el de
  administrador de plataforma ni roles de otra tienda.

## Acciones que mueven dinero

No existe la acción "reembolsar". OrderFlow solicita el reembolso solo, una vez y por el total de la
orden, como consecuencia de otra acción. Quien la hace no elige el monto ni a quién se paga.

| Acción | Permiso | Cuándo solicita el reembolso |
|---|---|---|
| Cancelar | `orders:cancel_own`, `orders:cancel` | Si la orden ya estaba pagada |
| Registrar entrega fallida | `orders:fail_delivery` | Solo si el paquete se perdió (`LOST`) |
| Recibir devolución | `orders:receive_return` | Siempre, salvo que ya se reembolsara por pérdida |

Un reembolso manual o por otro monto ([tarea](https://app.clickup.com/t/1dffe4jeamx)) será una acción
nueva con su propio permiso.

## Acciones de las APIs

### orders-inventory

| Ruta | Acción | Permiso |
|---|---|---|
| `GET /products` | Listar productos | `catalog:read`; `on_hand` y `reserved` piden `stock:read` |
| `GET /products/{sku}` | Ver un producto | `catalog:read`; `on_hand` y `reserved` piden `stock:read` |
| `POST /products` | Dar de alta un producto | `products:create`; con `initial_stock` mayor que 0, también `stock:adjust` |
| `POST /products/{sku}/stock-adjustments` | Ajustar stock | `stock:adjust` |
| `PUT /products/{sku}/price` | Cambiar el precio | `products:change_price` |
| `POST /carts` | Abrir un carrito | `carts:use_own` |
| `GET /carts/{cart_id}` | Ver el carrito | `carts:use_own` |
| `POST /carts/{cart_id}/items` | Agregar un producto | `carts:use_own` |
| `PUT /carts/{cart_id}/items/{sku}` | Cambiar la cantidad | `carts:use_own` |
| `DELETE /carts/{cart_id}/items/{sku}` | Quitar un producto | `carts:use_own` |
| `POST /carts/{cart_id}/items/{sku}/price-acceptance` | Aceptar el precio nuevo | `carts:use_own` |
| `POST /carts/{cart_id}/checkout` | Comprar el carrito | `orders:create_own` |
| `POST /orders` | Crear una orden sin carrito | `orders:create_own` |
| `GET /orders/{order_id}` | Ver una orden | `orders:read` o `orders:read_own` |
| `POST /orders/{order_id}/payment-transactions` | Iniciar el pago | `orders:pay_own` |
| `POST /orders/{order_id}/payment` | Confirmar el pago | `orders:pay_own` |
| `POST /orders/{order_id}/cancellation` | Cancelar | `orders:cancel` (motivo `CUSTOMER` o `STORE`) o `orders:cancel_own` (solo `CUSTOMER`) |
| `POST /orders/{order_id}/dispatch` | Despachar | `orders:dispatch` |
| `POST /orders/{order_id}/deliver` | Marcar entregada | `orders:deliver` |
| `POST /orders/{order_id}/fail-delivery` | Registrar entrega fallida o pérdida | `orders:fail_delivery` |
| `POST /orders/{order_id}/retract` | Pedir el retracto | `orders:retract_own` |
| `POST /orders/{order_id}/receive-return` | Recibir la devolución | `orders:receive_return` |
| `GET /tenants/{tenant_id}` | Ver moneda y políticas | `store:read` |
| `PUT /tenants/{tenant_id}/policies` | Cambiar las políticas | `store:edit_policies` |

- **Alta con stock inicial:** sin la segunda condición, quien solo administra el catálogo podría sumar
  unidades a la bodega creando un producto.
- **Motivo al cancelar:** atención al cliente registra `CUSTOMER` cuando el cliente lo pidió por
  teléfono o correo, y `STORE` cuando lo decide la tienda. El cliente no puede declarar que canceló la
  tienda.

### audit-catalog

| Ruta | Acción | Permiso |
|---|---|---|
| `GET /catalog/products` | Listar fichas con sus atributos | `catalog:read` |
| `GET /catalog/products/{sku}` | Ver una ficha | `catalog:read` |
| `POST /catalog/products` | Crear la ficha de un producto | `products:create` |
| `PUT /catalog/products/{sku}/attributes` | Reemplazar los atributos | `products:edit_details` |
| `PATCH /catalog/products/{sku}/attributes` | Cambiar algunos atributos | `products:edit_details` |
| `DELETE /catalog/products/{sku}/attributes/{name}` | Quitar un atributo | `products:edit_details` |
| `DELETE /catalog/products/{sku}` | Borrar la ficha (el producto sigue a la venta en orders-inventory) | `products:delete_details` |
| `GET /orders/{order_id}/timeline` | Ver la línea de tiempo de una orden | `orders:read_timeline` |
| `PUT /tenants/{tenant_id}/brand` | Reemplazar la marca | `store:edit_brand` |

### Conexión en vivo (`/ws`)

Los avisos muestran los mismos datos que las consultas, así que cada suscripción pide un permiso de
lectura. Vale para `subscribe` y para `resume`.

| Canal | Permiso |
|---|---|
| `order` | `orders:read` o `orders:read_own` |
| `stock` | `stock:read` (sus avisos incluyen unidades en bodega y reservadas) |
| `cart` | `carts:use_own` (sus avisos solo incluyen precio y disponibles) |

### Sin permiso

| Ruta o proceso | Por qué |
|---|---|
| `GET /health` en las dos APIs | Lo consulta la infraestructura y no entrega datos del negocio |
| `GET /tenants/{tenant_id}/brand` | La pantalla de inicio de sesión muestra la marca antes de saber quién es la persona |
| `POST /simulated-webpay/payments` | Imita el sitio de la pasarela de pago, que es externo; solo existe en desarrollo y demostración |
| Vencer órdenes impagas, publicar eventos, conciliar pagos y registrar la auditoría | Los hace el sistema, no una persona |

## Acciones que todavía no existen

Su permiso queda reservado para que los roles estén completos desde el principio.

| Acción | Permiso | Cuándo |
|---|---|---|
| Listar órdenes: `GET /orders` | `orders:read`; con `orders:read_own`, solo las propias | [4.3.2](https://app.clickup.com/t/1dffe4jg49z), este sprint |
| Cambiar la imagen de un producto | `products:edit_details` | [4.2.2](https://app.clickup.com/t/1dffe4jg49y), este sprint |
| Ver usuarios, asignar roles y ver la actividad de los administradores | `users:read`, `users:assign_roles`, `activity:read` | Con el [inicio de sesión](https://app.clickup.com/t/1dffe4jg4a3) |
| Crear una tienda desde la API | `stores:create` | Hoy se crea con `make migrate`; sin fecha |

Dar de alta productos, cambiar precios, editar atributos, políticas y marca ya existen en las APIs,
pero el panel de la v0.4.0 no tiene pantallas para ellas.
