# frontend

Panel de OrderFlow en Angular + TypeScript, construido como micro frontends con
[Native Federation](https://native-federation.com): un shell y un remoto por vista. Cada uno se
construye y se publica por separado, y si uno falla los demás siguen funcionando. Qué muestra cada
pantalla y por qué se eligió esta arquitectura está en [`docs/ui-spec.md`](../docs/ui-spec.md).

| Proyecto            | Qué es                                                                     | Puerto |
| ------------------- | -------------------------------------------------------------------------- | ------ |
| `apps/shell`        | Navegación, avisos, carga de los remotos y página de error                 | 4200   |
| `apps/mf-catalogo`  | Catálogo y stock                                                           | 4201   |
| `apps/mf-carrito`   | Carrito                                                                    | 4202   |
| `apps/mf-ordenes`   | Órdenes                                                                    | 4203   |
| `apps/mf-auditoria` | Línea de tiempo de auditoría                                               | 4204   |
| `libs/ui`           | Componentes compartidos (`@orderflow/ui`)                                  |        |
| `libs/api`          | Cliente generado de las dos APIs, `ApiError` y permisos (`@orderflow/api`) |        |
| `libs/live`         | Conexión en vivo (`@orderflow/live`)                                       |        |

Las cuatro vistas ya están construidas.

## Instalar Node

El panel necesita Node 26 (también funciona con 24.15 o posterior). La versión que usa el CI está en
[`.nvmrc`](.nvmrc).

| Sistema       | Comando                                                                    |
| ------------- | -------------------------------------------------------------------------- |
| Windows       | `winget install OpenJS.NodeJS.LTS`                                         |
| Linux y macOS | `nvm install` dentro de `frontend/` ([nvm](https://github.com/nvm-sh/nvm)) |

Después, en una terminal nueva: `node --version`.

## Comandos

Desde `frontend/`. Entre paréntesis, el equivalente con `make` desde la raíz.

| Comando                | Qué hace                                                                          |
| ---------------------- | --------------------------------------------------------------------------------- |
| `npm ci`               | Instala las dependencias del lockfile (`make panel-install`).                     |
| `npm run dev`          | Shell y remotos con recarga automática en <http://localhost:4200> (`make panel`). |
| `npm run api:generate` | Genera el cliente de las APIs desde su código (`make panel-api`).                 |
| `npm run api:check`    | Falla si ese cliente no coincide con las APIs. Lo corre el CI.                    |
| `npm run lint`         | ESLint, límites entre micro frontends y tipos (`make panel-lint` suma Prettier).  |
| `npm run format`       | Aplica Prettier.                                                                  |
| `npm test`             | `ng test` de cada proyecto con cobertura 100 % (`make panel-test`).               |
| `npm test -- shell ui` | Solo esos proyectos. También sirve con `build` y `dev`.                           |
| `npm run build`        | Build de producción del shell y de cada remoto, en `dist/`.                       |
| `npm run preview`      | Sirve esos builds, y otro panel con el carrito caído en <http://localhost:4210>.  |
| `npm run e2e`          | Playwright sobre los builds (`make panel-e2e` construye antes).                   |

La primera vez, Playwright necesita su navegador: `npx playwright install chromium`. Para usar uno ya
instalado: `PLAYWRIGHT_CHANNEL=msedge npm run e2e` (o `chrome`).

## Tema visual

Los colores, la letra y las formas están en [`styles.css`](styles.css) y se explican en
[`docs/ui-spec.md` §3.2](../docs/ui-spec.md). Una vista usa las variables (`var(--card)`, `var(--ok)`),
nunca un color escrito a mano: así funciona en claro, en oscuro y con el color de cada tienda.

`@orderflow/ui` trae las piezas comunes:

| Componente                           | Para qué                                                       |
| ------------------------------------ | -------------------------------------------------------------- |
| `of-product-card`                    | Producto como etiqueta: foto, precio, código de barras y stock |
| `of-badge`                           | Estado con color, texto e ícono                                |
| `of-barcode`                         | Código de barras Code 39 del SKU                               |
| `of-buy-button`                      | Comprar o crear la orden una sola vez, y abrir su detalle      |
| `of-dialog`                          | Diálogo modal; al cerrarse emite `closed` y devuelve el foco   |
| `of-state-message`, clase `skeleton` | Vista vacía o con error, y carga                               |
| `of-scheme-switch`                   | Claro u oscuro; `Scheme` guarda la elección                    |
| `of-product-photo`                   | Foto del producto; sin ella, la imagen genérica                |
| `of-icon`                            | Íconos                                                         |

Las imágenes de `apps/shell/public/assets/products` son la genérica y las fotos de los datos de ejemplo, con
su origen y licencia en [`LICENCIAS.md`](apps/shell/public/assets/products/LICENCIAS.md).

Los botones son `<button>`: `class="primary"` para la acción principal y `class="quiet"` para la menor.
`Store`, de `@orderflow/api`, aplica la marca de la tienda y da su zona horaria.

## Cliente de las APIs

`libs/api/src/lib/generated` se genera con [ng-openapi-gen](https://github.com/cyclosproject/ng-openapi-gen)
y no se edita a mano. Al cambiar una ruta o un esquema de orders-inventory o audit-catalog, corre
`npm run api:generate` e incluye el resultado en el mismo PR: si falta, el CI falla. Necesita
[uv](https://docs.astral.sh/uv/) y no necesita las APIs ni sus bases levantadas.

```ts
import { ApiError, newIdempotencyKey, OrdersClient } from '@orderflow/api';

const key = newIdempotencyKey(); // una por operación; la misma al repetirla
orders.createOrder({ 'Idempotency-Key': key, body: { items: [{ sku: 'TSH-001', quantity: 2 }] } });
```

- Cada ruta es un método con el nombre de su función en Python (`create_order` → `createOrder`).
- `createOrder$Response` entrega además las cabeceras, como `Idempotent-Replayed`. `StockAdjustments`, en
  `mf-catalogo`, muestra cómo repetir un envío cuyo resultado no se conoce.
- Para comprar un carrito o crear una orden no se llama al cliente directamente, sino con `of-buy-button`:

  ```html
  <of-buy-button [purchase]="{ cart_id: cart.cart_id }" [disabled]="cart.price_changes" />
  ```

  Usa `Purchases`, que envía cada compra con una sola clave y la repite en silencio hasta conocer el
  resultado ([`docs/ui-spec.md` §7.1](../docs/ui-spec.md)). `Purchases.open(compra)` dice si hay una sin
  resultado: mientras tanto la pantalla no deja editar los datos. Si el cliente cambia el carrito después de
  un rechazo, la pantalla llama a `dismiss()` del botón para borrar ese mensaje. `Purchases.keyOf(orden)` es
  la clave con que se creó, si se creó en este navegador.

- `CartStore` es el carrito del navegador, compartido por la barra, el catálogo y su vista. `add(sku, cantidad)`
  crea uno si hace falta y devuelve `added`, `renewed` (había vencido y se armó otro) o `locked` (hay una
  compra sin resultado). Los cambios van de a uno; si uno falla, vuelve a leer el carrito.
- `Products` da el nombre y la foto de cada producto: las órdenes y los eventos solo traen su SKU.
- Toda petición espera 15 s como máximo y todo error de HTTP llega como `ApiError`.

## Conexión en vivo

`Live` mantiene una conexión con [`/ws`](../docs/live-protocol.md) por pestaña. Cada vista sigue lo que
muestra y deja de seguirlo al destruirse:

```ts
import { Live } from '@orderflow/live';

live.order(id).pipe(takeUntilDestroyed()).subscribe((update) => { … });
live.stock(); // stock y precio de todos los productos
live.cart(toObservable(this.skus)); // la lista completa, cada vez que cambia
```

| `update.type`   | Qué hace la vista                                                                                      |
| --------------- | ------------------------------------------------------------------------------------------------------ |
| `event`         | Aplica el evento del producto (stock o precio). Con uno de una orden, vuelve a leer su dato por REST.  |
| `stock_changed` | Aplica lo disponible al producto del carrito. Si no alcanza, relee el carrito antes de decirlo.        |
| `price_changed` | Vuelve a leer el carrito: un aviso atrasado no puede reemplazar al precio vigente.                     |
| `reload`        | Lee su dato por REST: la suscripción recién quedó activa o se perdieron cambios. Ya está suscrita.     |
| `unavailable`   | El servidor rechazó lo pedido. Para "Reintentar", se suscribe de nuevo. Después puede llegar `reload`. |

`live.state()` es el estado del indicador, `live.lastEventAt()` la hora del último evento y
`live.retryNow()` el botón "Reintentar ahora". Las reconexiones y la reanudación no requieren nada de
la vista.

## Permisos

`Permissions.can('stock:adjust')` dice si se muestra un botón. Responde siempre que sí hasta que exista
el inicio de sesión. Los nombres son los de [`docs/roles-and-permissions.md`](../docs/roles-and-permissions.md):
`npm run lint` falla si la lista del panel y la del documento difieren.

## Configuración por entorno

Dos archivos se sirven junto al shell y se pueden reemplazar sin recompilar nada:

- [`federation.manifest.json`](apps/shell/public/federation.manifest.json): dirección de cada remoto.
- [`config.json`](apps/shell/public/config.json): direcciones de orders-inventory y audit-catalog.

Las dos APIs deben tener el origen del shell en `ALLOWED_ORIGINS` (`.env`, con
`http://localhost:4200` en `.env.example`); si no, el navegador bloquea las peticiones y la conexión en
vivo. Los remotos no hacen falta: su código corre dentro de la página del shell. Solo
para abrir el catálogo sin el shell hay que agregar `http://localhost:4201`.

## Reglas

- Un remoto importa sus propios archivos y `@orderflow/*`, nunca otro remoto ni el shell. Lo comprueba
  una regla propia de ESLint, [`eslint-boundaries.js`](eslint-boundaries.js), que tiene sus pruebas.
- Para ir de una vista a otra se navega a su ruta.
- Las dependencias van con versión exacta. Angular y Native Federation se actualizan juntos.
