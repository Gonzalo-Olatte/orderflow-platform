import { expect, Page, test } from '@playwright/test';

const DOWN_CART = 'http://localhost:4210';
const VIEWS = [
  { link: 'Catálogo y stock', url: /\/catalogo$/, heading: 'Catálogo y stock' },
  { link: 'Órdenes', url: /\/ordenes$/, heading: 'Órdenes' },
  { link: 'Auditoría', url: /\/auditoria$/, heading: 'Auditoría' },
];
const VIEW_ERROR = 'No pudimos abrir esta vista';

const heading = (page: Page) => page.getByRole('main').getByRole('heading', { level: 1 });
const openFromNav = (page: Page, link: string) =>
  page.getByRole('banner').getByRole('link', { name: link, exact: true }).click();

// El panel se prueba solo: las dos APIs y la conexión en vivo las responde la prueba.
const headers = { 'Access-Control-Allow-Origin': '*' };

const product = (sku: string, name: string, price: string, on_hand: number, reserved: number) => ({
  sku,
  name,
  price,
  currency: 'CLP',
  on_hand,
  reserved,
  available: on_hand - reserved,
});
const JACKET = product('AND-CHA-001', 'Chaqueta cortaviento', '89990.00', 5, 2);
const BOOTS = product('AND-BOT-014', 'Botas de trekking', '129990.00', 32, 1);
const PRODUCTS = [
  JACKET,
  BOOTS,
  product('AND-MOC-207', 'Mochila de montaña', '54990.00', 4, 4),
  product('LMT-009', 'Supercalifragilisticoespialidoso edición limitada', '1234567890.00', 9, 0),
];
const DETAILS = {
  products: [
    {
      sku: JACKET.sku,
      image: { url: '/assets/products/jacket.webp', alt: 'Chaqueta azul y naranja con capucha' },
      attributes: {
        categoria: 'Ropa',
        descripcion: 'Corta el viento y la lluvia ligera.',
        marca: 'Ruta Sur',
        material: 'Impermeable',
        talla: 'M',
      },
    },
    {
      sku: 'AND-BOT-014',
      image: { url: '/assets/products/boots.webp', alt: 'Botas de cuero sobre una roca' },
      attributes: { categoria: 'Calzado', marca: 'Nevado', talla: 42 },
    },
  ],
  next_after: null,
};

const PENDING = {
  order_id: '7f3a1b2c-0000-4000-8000-000000000001',
  status: 'PENDING_PAYMENT',
  created_at: '2026-12-30T15:00:00Z',
  pay_until: '2099-12-31T03:10:00Z',
  seconds_left: 900,
  currency: 'CLP',
  total: '309970.00',
  lines: [
    { sku: 'AND-BOT-014', quantity: 1, unit_price: '129990.00', subtotal: '129990.00' },
    { sku: JACKET.sku, quantity: 2, unit_price: '89990.00', subtotal: '179980.00' },
  ],
};
const ORDER_URL = `http://localhost:8000/orders/${PENDING.order_id}`;
/** Una orden en cada estado, con los textos más largos que puede mostrar. */
const ORDERS = [
  PENDING,
  { status: 'AWAITING_DISPATCH' },
  { status: 'IN_DISPATCH', courier: 'Chilexpress', tracking_number: 'CX-0001-0002-0003-0004' },
  { status: 'DELIVERED', retract_until: '2099-12-31T03:00:00Z' },
  { status: 'DELIVERY_FAILED', delivery_failure_reason: 'LOST' },
  { status: 'RETURN_PENDING' },
  { status: 'RETURNED', delivery_failure_reason: 'UNREACHABLE' },
  { status: 'CANCELLED', cancel_reason: 'PAYMENT_EXPIRED' },
].map((change, index) => ({
  ...PENDING,
  ...change,
  order_id: PENDING.order_id.replace(/1$/, String(index + 1)),
}));

/** Responde las órdenes con el estado que tenga `current` en cada momento. */
async function serveOrders(page: Page, current: () => object[]) {
  await page.route('http://localhost:8000/orders?*', (route) =>
    route.fulfill({ headers, json: { orders: current(), next_after: null } }),
  );
  await page.route('http://localhost:8000/orders', (route) =>
    route.fulfill({ headers, json: { orders: current(), next_after: null } }),
  );
  await page.route('http://localhost:8000/orders/*', (route) => {
    const id = route.request().url().split('/').at(-1);
    const found = current().find((one) => (one as { order_id: string }).order_id === id);
    return found
      ? route.fulfill({ headers, json: found })
      : route.fulfill({ headers, status: 404, json: { error: 'OrderNotFoundError' } });
  });
}

const timelineEvent = (position: number, event_type: string, payload: object) => ({
  event_id: `00000000-0000-4000-8000-00000000000${String(position)}`,
  event_type,
  event_version: 1,
  position,
  occurred_at: `2026-12-30T15:0${String(position)}:07Z`,
  recorded_at: `2026-12-30T15:0${String(position)}:08Z`,
  correlation_id: '5f877441-6c1e-4d5e-9a3b-0b2c7d4e8f10',
  payload,
});
const CREATED = timelineEvent(1, 'OrderCreated', {
  lines: PENDING.lines,
  total: PENDING.total,
  currency: 'CLP',
});
const PAID = timelineEvent(2, 'OrderPaid', {
  total: PENDING.total,
  currency: 'CLP',
  payment_ref: 'WP-0001-0002-0003-0004',
});
const REFUND = timelineEvent(3, 'RefundRequested', {
  amount: PENDING.total,
  currency: 'CLP',
  reason: 'CANCELLED_CUSTOMER',
});

/** Responde la línea de tiempo de cualquier orden con los eventos de cada momento. */
async function serveTimeline(page: Page, current: () => object[]) {
  await page.route('http://localhost:8001/orders/*/timeline', (route) =>
    current().length > 0
      ? route.fulfill({ headers, json: { events: current() } })
      : route.fulfill({ headers, status: 404, json: { error: 'OrderTimelineNotFoundError' } }),
  );
}

const CART_ID = 'c0000000-0000-4000-8000-000000000001';
const cartItem = (
  { sku, name, price }: typeof JACKET,
  quantity: number,
  unit_price = price,
  current_price = unit_price,
) => ({
  sku,
  name,
  quantity,
  unit_price,
  currency: 'CLP',
  current_price,
  current_currency: 'CLP',
  price_change:
    current_price === unit_price
      ? null
      : Number(current_price) > Number(unit_price)
        ? 'UP'
        : 'DOWN',
  subtotal: String(Number(unit_price) * quantity),
});
type CartItem = ReturnType<typeof cartItem>;

/** Un carrito con estado: guarda los cambios como lo haría orders-inventory. */
class FakeCart {
  items: CartItem[] = [];
  secondsLeft = 7200;
  orderId: string | null = null;
  expired = false;
  readonly purchases: string[] = [];
  /** Lo que cambia en la tienda entre que se envía la compra y se responde. */
  beforeCheckout: () => void = () => undefined;
  private notify: ((message: object) => void) | null = null;

  static async open(page: Page, items: CartItem[] = []): Promise<FakeCart> {
    const cart = new FakeCart();
    cart.items = items;
    await cart.serve(page);
    if (items.length > 0) {
      const saved = {
        cart_id: CART_ID,
        items: items.map(({ sku, quantity }) => ({ sku, quantity })),
      };
      await page.addInitScript((value) => {
        // Solo la primera vez: recargar no deshace lo que hizo la vista.
        if (sessionStorage.getItem('cart-ready') !== null) return;
        sessionStorage.setItem('cart-ready', 'yes');
        localStorage.setItem('orderflow.cart', value);
      }, JSON.stringify(saved));
    }
    return cart;
  }

  /** Responde también a otra pestaña que use el mismo carrito. */
  async serve(page: Page): Promise<void> {
    await page.route(/^http:\/\/localhost:8000\/carts/, (route) => {
      const request = route.request();
      const cors = {
        ...headers,
        'Access-Control-Allow-Headers': 'content-type, idempotency-key',
        'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE',
      };
      if (request.method() === 'OPTIONS') return route.fulfill({ headers: cors });
      const { status, body } = this.respond(
        request.method(),
        new URL(request.url()).pathname.split('/').slice(2),
        (request.postDataJSON() ?? {}) as { sku?: string; quantity?: number; price?: string },
        request.headers()['idempotency-key'] ?? '',
      );
      return route.fulfill({ headers: cors, status, json: body });
    });
  }

  /** Atiende la conexión en vivo; `true` cuando la vista ya sigue al carrito. */
  async live(page: Page): Promise<() => boolean> {
    await page.routeWebSocket('ws://localhost:8001/ws', (socket) => {
      socket.onMessage((data) => {
        const message = JSON.parse(String(data)) as { type: string; channel?: string };
        if (message.type === 'ping') socket.send(JSON.stringify({ type: 'pong' }));
        if (message.type !== 'subscribe' || message.channel !== 'cart') return;
        // Sin confirmarla: así lo único que hace releer es el aviso.
        this.notify = (notice) => {
          socket.send(JSON.stringify(notice));
        };
      });
    });
    return () => this.notify !== null;
  }

  send(change: object): void {
    const occurred_at = '2026-12-30T15:00:00Z';
    this.notify?.({ event_id: crypto.randomUUID(), position: 1, occurred_at, ...change });
  }

  reprice(sku: string, price: string): void {
    this.items = this.items.map((item) =>
      item.sku === sku
        ? cartItem({ ...JACKET, ...item, price }, item.quantity, item.unit_price, price)
        : item,
    );
  }

  private json() {
    const price_changes = this.items.some(({ price_change }) => price_change !== null);
    return {
      cart_id: CART_ID,
      status: this.orderId === null ? 'ACTIVE' : 'CHECKED_OUT',
      items: this.items,
      total: String(this.items.reduce((sum, { subtotal }) => sum + Number(subtotal), 0)),
      currency: 'CLP',
      expires_at: '2099-12-31T03:00:00Z',
      seconds_left: this.orderId === null ? this.secondsLeft : null,
      order_id: this.orderId,
      price_changes,
    };
  }

  private respond(
    method: string,
    [, what, sku, acceptance]: string[],
    body: { sku?: string; quantity?: number; price?: string },
    key: string,
  ): { status: number; body: object } {
    if (method === 'POST' && what === undefined) {
      this.items = [];
      this.expired = false;
      return { status: 201, body: this.json() };
    }
    if (this.expired) return { status: 410, body: { error: 'CartExpiredError' } };
    if (what === 'checkout') {
      this.purchases.push(key);
      this.beforeCheckout();
      const changes = this.items
        .filter(({ price_change }) => price_change !== null)
        .map(({ sku, unit_price, current_price }) => ({
          sku,
          previous_price: unit_price,
          current_price,
        }));
      if (changes.length > 0) {
        return { status: 409, body: { error: 'CartPriceChangedError', changes } };
      }
      this.orderId = PENDING.order_id;
      return { status: 201, body: PENDING };
    }
    if (acceptance !== undefined) {
      const { price = '' } = body;
      this.items = this.items.map((item) =>
        item.sku === sku ? cartItem({ ...JACKET, ...item, price }, item.quantity, price) : item,
      );
    } else if (method === 'POST') {
      const found = PRODUCTS.find((one) => one.sku === body.sku) ?? JACKET;
      this.items = [...this.items, cartItem(found, body.quantity ?? 0)];
    } else if (method === 'PUT') {
      this.items = this.items.map((item) =>
        item.sku === sku
          ? cartItem({ ...JACKET, ...item, price: item.unit_price }, body.quantity ?? 0)
          : item,
      );
    } else if (method === 'DELETE') {
      this.items = this.items.filter((item) => item.sku !== sku);
    }
    return { status: 200, body: this.json() };
  }
}

const cartLine = (page: Page, name: string) =>
  page
    .getByRole('main')
    .getByRole('listitem')
    .filter({ has: page.getByRole('heading', { name }) });

const card = (page: Page, name: string) =>
  page.locator('of-product-card').filter({ has: page.getByRole('heading', { name }) });

async function useBrand(page: Page, brand: object) {
  await page.route('http://localhost:8001/tenants/default/brand', (route) =>
    route.fulfill({
      headers,
      json: {
        display_name: 'Tienda Puerto',
        scheme: 'light',
        colors: { primary: '#F2B705', on_primary: '#1A1A1A' },
        icons: {
          logo: '/assets/brand/orderflow-logo.svg',
          favicon: '/assets/brand/orderflow-favicon.png',
        },
        images: {
          empty_catalog: '/assets/brand/empty-catalog.svg',
          empty_cart: '/assets/brand/empty-cart.svg',
          empty_orders: '/assets/brand/empty-orders.svg',
          error: '/assets/brand/error.svg',
        },
        ...brand,
      },
    }),
  );
}

test.beforeEach(({ page }) => servePanel(page));

async function servePanel(page: Page) {
  await useBrand(page, {});
  await page.route('http://localhost:8000/tenants/default', (route) =>
    route.fulfill({
      headers,
      json: { currency: 'CLP', policies: { locale: 'es-CL', timezone: 'America/Santiago' } },
    }),
  );
  await page.route('http://localhost:8000/products', (route) =>
    route.fulfill({ headers, json: PRODUCTS }),
  );
  await page.route('http://localhost:8001/catalog/products?*', (route) =>
    route.fulfill({ headers, json: DETAILS }),
  );
  await serveOrders(page, () => []);
  await serveTimeline(page, () => [CREATED]);
  await page.routeWebSocket('ws://localhost:8001/ws', (socket) => {
    socket.onMessage(() => {
      socket.send(JSON.stringify({ type: 'pong' }));
    });
  });
}

async function expectOtherViewsWork(page: Page) {
  for (const view of VIEWS) {
    await openFromNav(page, view.link);
    await expect(page).toHaveURL(view.url);
    await expect(heading(page)).toHaveText(view.heading);
  }
}

test('el shell abre las cuatro vistas, cada una desde su remoto', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await page.goto('/');

  await expect(heading(page)).toHaveText('Catálogo y stock');
  await openFromNav(page, 'Carrito');
  await expect(heading(page)).toHaveText('Carrito');
  await expectOtherViewsWork(page);
  await serveOrders(page, () => [{ ...PENDING, order_id: '7f3a' }]);
  await page.goto('/ordenes/7f3a/auditoria');
  await expect(heading(page)).toHaveText('Auditoría de la orden 7f3a');

  expect(errors).toEqual([]);
});

test('la barra muestra la tienda y la conexión, y recuerda el modo elegido', async ({ page }) => {
  await page.goto('/');
  const bar = page.getByRole('banner');
  await expect(bar.getByRole('img', { name: 'Logo de Tienda Puerto' })).toHaveJSProperty(
    'naturalWidth',
    42,
  );
  await expect(bar).toHaveCSS('background-color', 'rgb(242, 183, 5)');
  await expect(bar.getByRole('button', { name: 'En vivo' })).toBeVisible();

  await bar.getByRole('button', { name: 'Mi cuenta' }).click();
  await expect(bar.getByRole('button', { name: 'Claro' })).toHaveAttribute('aria-pressed', 'true');
  await bar.getByRole('button', { name: 'Oscuro' }).click();
  await page.keyboard.press('Escape');
  await expect(bar.getByRole('button', { name: 'Oscuro' })).toBeHidden();
  await expect(bar.getByRole('button', { name: 'Mi cuenta' })).toBeFocused();

  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-scheme', 'dark');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(23, 18, 13)');
});

test('el shell entrega la imagen genérica y las fotos de ejemplo en WebP', async ({ page }) => {
  await page.goto('/');
  const photos = ['backpack', 'beanie', 'boots', 'flask', 'jacket', 'mug', 'sweater', 'tent'];
  for (const name of ['generic', ...photos]) {
    const url = `/assets/products/${name}.webp`;
    const response = await page.request.get(url);
    expect(response.headers()['content-type']).toBe('image/webp');
    const width = await page.evaluate(async (src) => {
      const image = new Image();
      image.src = src;
      await image.decode();
      return image.naturalWidth;
    }, url);
    expect(width).toBeGreaterThan(500);
  }
});

for (const width of [320, 390, 600, 768, 1366, 1920]) {
  test(`la barra cabe en una ventana de ${String(width)} px`, async ({ page }) => {
    await useBrand(page, { display_name: 'Supercalifragilisticoespialidoso y Compañía Limitada' });
    await FakeCart.open(page, [cartItem(BOOTS, 120)]);
    await page.setViewportSize({ width, height: 800 });
    await page.goto('/');
    await expect(page.getByRole('img', { name: /Logo de Supercali/ })).toBeVisible();
    await expect(card(page, 'Supercali')).toBeVisible();
    await expect(page.locator('.count', { hasText: '120' })).toBeInViewport({ ratio: 1 });
    // La tarjeta recorta lo que se sale de ella: el ancho de la página no lo delata.
    const clipped = await page.locator('of-product-card .actions button').evaluateAll(
      (buttons) =>
        buttons.filter((button) => {
          const edge = button.closest('of-product-card')?.getBoundingClientRect().right ?? 0;
          return button.getBoundingClientRect().right > edge;
        }).length,
    );
    expect(clipped).toBe(0);
    const cartLink = page.getByRole('banner').getByRole('link', { name: /^Carrito/ });
    const edges = await cartLink.evaluate((link) => [
      link.querySelector('.count')?.getBoundingClientRect().right,
      link.getBoundingClientRect().right,
    ]);
    expect(edges[0]).toBeLessThan(edges[1] ?? 0);
    await expect(page.getByRole('searchbox')).toBeInViewport({ ratio: 1 });
    await page.getByRole('button', { name: 'Mi cuenta' }).click();
    await expect(page.getByRole('heading', { name: 'Mis datos' })).toBeInViewport({ ratio: 1 });
    const account = await page.getByRole('button', { name: 'Mi cuenta' }).boundingBox();
    const menu = await page.locator('#account-menu').boundingBox();
    expect(menu?.y).toBeGreaterThanOrEqual((account?.y ?? 0) + (account?.height ?? 0));
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBe(0);
  });
}

/** Contraste (WCAG) de cada texto visible contra el primer fondo opaco que tiene detrás. */
function lowContrast() {
  const pixel = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const rgba = (color: string) => {
    if (!pixel) throw new Error('Sin canvas');
    pixel.clearRect(0, 0, 1, 1);
    pixel.fillStyle = color;
    pixel.fillRect(0, 0, 1, 1);
    return [...pixel.getImageData(0, 0, 1, 1).data];
  };
  const luminance = (color: number[]) =>
    [0.2126, 0.7152, 0.0722].reduce((sum, weight, index) => {
      const value = (color[index] ?? 0) / 255;
      return sum + weight * (value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
    }, 0);
  const background = (element: Element | null): number[] => {
    if (element === null) return [255, 255, 255, 255];
    const color = rgba(getComputedStyle(element).backgroundColor);
    if (color[3] === 0) return background(element.parentElement);
    if (color[3] !== 255) throw new Error(`Fondo translúcido en ${element.outerHTML}`);
    return color;
  };
  const texts = [...document.querySelectorAll('header *, main *')].filter(
    (element) =>
      element.checkVisibility() &&
      [...element.childNodes].some((node) => node.nodeType === 3 && node.textContent?.trim()),
  );
  if (texts.length === 0) throw new Error('No hay textos que medir');
  return texts.flatMap((element) => {
    const pair = [luminance(rgba(getComputedStyle(element).color)), luminance(background(element))];
    const ratio = (Math.max(...pair) + 0.05) / (Math.min(...pair) + 0.05);
    return ratio < 4.5 ? [`${element.textContent.trim()}: ${ratio.toFixed(2)}`] : [];
  });
}

for (const scheme of ['light', 'dark']) {
  for (const [primary, on_primary] of [
    ['#1F3A5F', '#FFFFFF'],
    ['#0F766E', '#FFFFFF'],
    ['#E11D48', '#FFFFFF'],
    ['#FFFF00', '#1A1A1A'],
    ['#FFFFFF', '#1A1A1A'],
  ]) {
    test(`los textos cumplen AA con la marca ${String(primary)} en ${scheme}`, async ({ page }) => {
      await useBrand(page, { scheme, colors: { primary, on_primary } });
      await serveOrders(page, () => ORDERS);
      await serveTimeline(page, () => [CREATED, PAID, REFUND]);
      const cart = await FakeCart.open(page, [
        cartItem(JACKET, 9, '79990.00', '89990.00'),
        cartItem(BOOTS, 1, '139990.00', '129990.00'),
      ]);
      cart.secondsLeft = 300;
      const timeline = `/ordenes/${PENDING.order_id}/auditoria`;
      const paths = [
        '/no-existe',
        '/catalogo',
        '/carrito',
        '/ordenes',
        '/ordenes/nueva',
        '/auditoria',
        timeline,
      ];
      for (const path of paths) {
        await page.goto(path);
        await expect(page.getByRole('img', { name: 'Logo de Tienda Puerto' })).toBeVisible();
        await expect(heading(page)).toBeVisible();
        if (path === '/catalogo') await expect(card(page, JACKET.name)).toBeVisible();
        if (path === '/carrito') {
          await expect(page.getByText('subió de $79.990')).toBeVisible();
          await expect(page.getByText('bajó de $139.990')).toBeVisible();
          await expect(page.getByText('Solo quedan 3 unidades; pediste 9.')).toBeVisible();
          await expect(page.getByText('está por vencer')).toBeVisible();
          // Ya pasó la espera para aceptar: se miden los botones activos.
          await expect(page.getByRole('button', { name: 'Aceptar nuevo precio' })).toBeEnabled();
        }
        if (path === '/ordenes') {
          await expect(page.locator('.order')).toHaveCount(ORDERS.length);
          await expect(page.getByRole('button', { name: 'Pagar' })).toBeVisible();
        }
        if (path === '/ordenes/nueva') {
          await page.getByRole('button', { name: `Agregar ${JACKET.name}` }).click();
        }
        if (path === '/auditoria') {
          await expect(page.locator('.recent a')).toHaveCount(ORDERS.length);
          await page.getByRole('button', { name: 'Ver línea de tiempo' }).click();
        }
        if (path === timeline) {
          await page.getByText('Ver detalle').first().click();
          await expect(page.getByRole('link', { name: 'Ver la orden' })).toBeVisible();
        }
        await page.getByRole('button', { name: 'Mi cuenta' }).click();
        await expect(page.locator('html')).toHaveAttribute('data-scheme', scheme);
        await expect(page.getByRole('heading', { name: 'Mis datos' })).toBeVisible();

        expect(await page.evaluate(lowContrast)).toEqual([]);
      }
      // Sobre un fondo transparente, un filtro cambiaría el texto y no lo que tiene detrás.
      await page.keyboard.press('Escape');
      const live = page.getByRole('banner').getByRole('button', { name: 'En vivo' });
      await live.hover();
      await expect(live).toHaveCSS('filter', 'none');
    });
  }
}

test('el catálogo se busca desde la barra, se filtra y muestra la ficha', async ({ page }) => {
  await page.goto('/ordenes');
  const search = page.getByRole('searchbox', { name: 'Buscar producto, SKU u orden' });
  await search.fill('CHAQUETA');
  await search.press('Enter');

  await expect(page).toHaveURL(/\/catalogo\?q=CHAQUETA$/);
  await expect(page.locator('of-product-card')).toHaveCount(1);
  await search.fill('');
  await expect(page.locator('of-product-card')).toHaveCount(4);

  await page.getByRole('checkbox', { name: 'Calzado' }).check();
  await expect(page.locator('of-product-card h2')).toHaveText(['Botas de trekking']);
  const clear = page.getByRole('button', { name: 'Quitar filtros' });
  await clear.press('Enter');
  // El botón desapareció: el foco sigue en la vista.
  await expect(heading(page)).toBeFocused();

  const from = page.getByRole('textbox', { name: 'Precio desde' });
  await from.pressSequentially('89.990');
  await expect(from).toHaveValue('89.990');
  await expect(page.locator('of-product-card')).toHaveCount(3);
  await clear.click();
  await expect(from).toHaveValue('');

  // Toda la tarjeta abre la ficha, no solo el nombre.
  await card(page, JACKET.name).click({ position: { x: 60, y: 60 } });
  const sheet = page.getByRole('dialog', { name: JACKET.name });
  await expect(sheet.getByText('Corta el viento y la lluvia ligera.')).toBeVisible();
  await expect(sheet.getByRole('img')).toHaveJSProperty('complete', true);
  await page.keyboard.press('Escape');
  await expect(sheet).toBeHidden();
});

test('ajustar el stock con el teclado devuelve el foco a la tarjeta', async ({ page }) => {
  let stock = JACKET;
  await page.route('http://localhost:8000/products', (route) =>
    route.fulfill({ headers, json: [stock] }),
  );
  await page.route('http://localhost:8000/products/AND-CHA-001/stock-adjustments', (route) => {
    if (route.request().method() === 'POST') stock = { ...JACKET, on_hand: 15, available: 13 };
    return route.fulfill({
      headers: { ...headers, 'Access-Control-Allow-Headers': 'content-type, idempotency-key' },
      json: stock,
    });
  });
  await page.goto('/');
  const name = card(page, JACKET.name).getByRole('button', { name: JACKET.name, exact: true });
  await name.focus();
  await page.keyboard.press('Enter');
  await page.getByRole('dialog').getByRole('button', { name: 'Ajustar stock' }).press('Enter');

  const dialog = page.getByRole('dialog', { name: 'Ajustar stock de Chaqueta cortaviento' });
  await dialog.getByRole('spinbutton').fill('10');
  await expect(dialog.getByText('En bodega pasará de 5 a 15.')).toBeVisible();
  await page.keyboard.press('Enter');

  await expect(dialog).toBeHidden();
  await expect(card(page, JACKET.name).locator('.count')).toHaveText(
    /^\s*13\s+libres, 2 apartadas/,
  );
  await expect(page.getByText('Stock ajustado: Chaqueta cortaviento')).toBeVisible();
  await expect(name).toBeFocused();
});

test('si se pierde la respuesta de un ajuste, otro Enter lo repite sin aplicarlo dos veces', async ({
  page,
}) => {
  let stock = JACKET;
  const keys: string[] = [];
  await page.route('http://localhost:8000/products', (route) =>
    route.fulfill({ headers, json: [stock] }),
  );
  await page.route('http://localhost:8000/products/AND-CHA-001/stock-adjustments', (route) => {
    const cors = {
      ...headers,
      'Access-Control-Allow-Headers': 'content-type, idempotency-key',
      'Access-Control-Expose-Headers': 'Idempotent-Replayed',
    };
    if (route.request().method() !== 'POST') return route.fulfill({ headers: cors });
    keys.push(route.request().headers()['idempotency-key'] ?? '');
    if (keys.length > 1) {
      return route.fulfill({ headers: { ...cors, 'Idempotent-Replayed': 'true' }, json: stock });
    }
    stock = { ...stock, on_hand: stock.on_hand + 10, available: stock.available + 10 };
    return route.abort();
  });
  await page.goto('/');
  await card(page, JACKET.name).getByRole('button', { name: 'Ajustar stock' }).click();
  const dialog = page.getByRole('dialog');
  const units = dialog.getByRole('spinbutton');
  await units.fill('10');
  await dialog.getByRole('button', { name: 'Guardar ajuste' }).press('Enter');

  await expect(dialog.getByText('No sabemos si el ajuste se guardó.')).toBeVisible();
  await expect(dialog.getByText('En bodega hay 15.')).toBeVisible();
  await expect(units).toBeFocused();
  await expect(units).toHaveValue('10');
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await card(page, JACKET.name).getByRole('button', { name: 'Ajustar stock' }).click();
  await expect(units).toHaveValue('10');
  await units.press('Enter');

  await expect(dialog).toBeHidden();
  await expect(page.getByText('El ajuste ya estaba guardado y no se repitió')).toBeVisible();
  expect(keys).toHaveLength(2);
  expect(keys[0]).not.toBe('');
  expect(keys[1]).toBe(keys[0]);
});

for (const width of [320, 390, 768, 1366, 1920]) {
  test(`las órdenes caben en una ventana de ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await serveOrders(page, () => ORDERS);
    const overflow = () =>
      page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );

    await page.goto('/ordenes');
    await expect(page.getByRole('button', { name: 'Pagar' })).toBeVisible();
    expect(await overflow()).toBe(0);
    await page.locator('.order').nth(2).click();
    await expect(page).toHaveURL(/3$/);
    const number = page.getByRole('heading', { level: 2, name: '7f3a1b2c' });
    await expect(number).toBeInViewport({ ratio: 1 });

    await page.goto('/ordenes/nueva');
    await page.getByRole('button', { name: `Agregar ${JACKET.name}` }).click();
    await expect(page.getByLabel(`Cantidad de ${JACKET.name}`)).toBeFocused();
    expect(await overflow()).toBe(0);
  });
}

test('crear una orden sin stock suficiente se corrige y se paga', async ({ page }) => {
  const cors = {
    ...headers,
    'Access-Control-Allow-Headers': 'content-type, idempotency-key',
  };
  const keys: string[] = [];
  let order: object = PENDING;
  await serveOrders(page, () => [order]);
  await page.route('http://localhost:8000/orders', (route) => {
    const request = route.request();
    if (request.method() !== 'POST') return route.fallback();
    keys.push(request.headers()['idempotency-key'] ?? '');
    return keys.length === 1
      ? route.fulfill({
          headers: cors,
          status: 409,
          json: {
            error: 'InsufficientStockError',
            detail: 'Stock insuficiente para AND-CHA-001: pedido 3, disponible 2',
          },
        })
      : route.fulfill({ headers: cors, status: 201, json: order });
  });
  await page.route('http://localhost:8000/orders', (route) =>
    route.request().method() === 'OPTIONS' ? route.fulfill({ headers: cors }) : route.fallback(),
  );
  await page.route(`http://localhost:8000/products/${JACKET.sku}`, (route) =>
    route.fulfill({ headers, json: { ...JACKET, reserved: 3, available: 2 } }),
  );
  await page.route(`${ORDER_URL}/payment-transactions`, (route) =>
    route.fulfill({
      headers: cors,
      json: { token: 't-1', amount: PENDING.total, currency: 'CLP', url: '', expires_at: '' },
    }),
  );
  await page.route('http://localhost:8000/simulated-webpay/payments', (route) =>
    route.fulfill({ headers: cors, json: {} }),
  );
  await page.route(`${ORDER_URL}/payment`, (route) => {
    order = { ...PENDING, status: 'AWAITING_DISPATCH', seconds_left: null, payment_ref: 'WP-1' };
    return route.fulfill({
      headers: cors,
      json: { order, payment_ref: 'WP-1', result: 'ACCEPTED' },
    });
  });

  await page.goto('/ordenes/nueva');
  await page.getByLabel('Buscar por nombre o SKU').fill('chaqueta');
  await page.getByRole('button', { name: `Agregar ${JACKET.name}` }).press('Enter');
  const quantity = page.getByLabel(`Cantidad de ${JACKET.name}`);
  await quantity.fill('3');
  const create = page.getByRole('button', { name: 'Crear orden' });
  await create.click();
  await expect(page.getByText('pedido 3, disponible 2')).toBeVisible();
  await page.getByRole('button', { name: 'Usar 2' }).click();
  await expect(quantity).toHaveValue('2');
  await create.click();

  await expect(page).toHaveURL(new RegExp(`/ordenes/${PENDING.order_id}$`));
  await expect(page.getByText(/^Orden creada\. Págala antes/)).toBeVisible();
  await expect(page.getByText(`Idempotency-Key ${keys[1] ?? ''}`)).toBeVisible();
  // Lo rechazado no creó nada: la orden corregida es otra compra, con otra clave.
  expect(keys[1]).not.toBe(keys[0]);

  await page.getByRole('button', { name: 'Pagar' }).press('Enter');
  const gateway = page.getByRole('dialog', { name: 'Pasarela de pago de prueba' });
  await gateway.getByRole('button', { name: 'Aprobar pago' }).press('Enter');
  await expect(gateway).toBeHidden();
  await expect(page.getByText('Pago aprobado')).toBeVisible();
  await expect(page.locator('.stamp')).toHaveText('Pagada, por despachar');
  await expect(page.getByRole('heading', { level: 2, name: '7f3a1b2c' })).toBeFocused();
});

test('sin órdenes lo dice con su ilustración', async ({ page }) => {
  await page.goto('/ordenes');
  await expect(page.getByText('Aún no hay órdenes')).toBeVisible();
  await expect(page.locator('.empty img')).toHaveJSProperty('naturalWidth', 200);
});

test('cancelar pide confirmación y muestra el stock que vuelve', async ({ page }) => {
  let order: object = PENDING;
  await serveOrders(page, () => [order]);
  await page.route(`${ORDER_URL}/cancellation`, (route) => {
    order = { ...PENDING, status: 'CANCELLED', cancel_reason: 'STORE', seconds_left: null };
    return route.fulfill({
      headers: { ...headers, 'Access-Control-Allow-Headers': 'content-type' },
      json: order,
    });
  });
  await page.goto('/ordenes');
  await page.getByRole('button', { name: 'Cancelar', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Cancelar' });
  await expect(dialog.getByText('Vuelven al stock 3 unidades.')).toBeVisible();
  await dialog.getByLabel('¿Quién cancela?').selectOption('Tienda');
  await dialog.getByRole('button', { name: 'Cancelar la orden' }).click();

  await expect(page.getByText('Orden cancelada: 3 unidades volvieron al stock')).toBeVisible();
  await expect(page.locator('.stamp')).toHaveText('Cancelada');
  await expect(page.locator('.order of-badge')).toHaveText('Cancelada');
});

test('buscar un número de orden la abre, y un número que no existe lo dice', async ({ page }) => {
  await serveOrders(page, () => ORDERS);
  await page.goto('/');
  const search = page.getByRole('searchbox', { name: 'Buscar producto, SKU u orden' });
  await search.fill(PENDING.order_id);
  await search.press('Enter');
  await expect(page.locator('.stamp')).toHaveText('Pendiente de pago');

  await search.fill('00000000-0000-4000-8000-000000000000');
  await search.press('Enter');
  await expect(page.getByText('No encontramos la orden')).toBeVisible();
});

test('se agrega desde el catálogo, se cambia la cantidad y se compra una sola vez', async ({
  page,
}) => {
  const cart = await FakeCart.open(page);
  await serveOrders(page, () => [PENDING]);
  await page.goto('/');
  await page
    .getByRole('button', { name: `Agregar ${JACKET.name} al carrito`, exact: true })
    .press('Enter');
  const dialog = page.getByRole('dialog', { name: `Agregar ${JACKET.name} al carrito` });
  const units = dialog.getByLabel('Cantidad');
  await expect(units).toBeFocused();
  await units.fill('4');
  await expect(dialog.getByText('Puedes agregar hasta 3')).toBeVisible();
  await units.fill('2');
  await units.press('Enter');
  await expect(dialog).toBeHidden();
  await expect(page.getByText(`Agregaste 2 × ${JACKET.name} al carrito`)).toBeVisible();

  await openFromNav(page, 'Carrito 2 unidades');
  const line = cartLine(page, JACKET.name);
  await expect(line.getByRole('img')).toHaveJSProperty('complete', true);
  await expect(page.getByText('Tu carrito vence en 2 h 0 min')).toBeVisible();
  await line.getByRole('button', { name: 'Agregar una unidad' }).press('Enter');
  await expect(page.locator('.figure')).toHaveText('$269.970');
  await expect(line.getByRole('button', { name: 'Agregar una unidad' })).toBeFocused();
  await expect(
    page.getByRole('banner').getByRole('link', { name: 'Carrito 3 unidades' }),
  ).toBeVisible();

  await page.getByRole('button', { name: 'Comprar' }).dblclick();
  await expect(page).toHaveURL(new RegExp(`/ordenes/${PENDING.order_id}$`));
  await expect(page.getByText(/^Orden creada\. Págala antes/)).toBeVisible();
  expect(cart.purchases).toHaveLength(1);
  await openFromNav(page, 'Carrito');
  await expect(page.getByText('Tu carrito está vacío')).toBeVisible();
  await expect(page.locator('of-state-message img')).toHaveJSProperty('naturalWidth', 200);
});

test('un precio que cambia en vivo bloquea la compra hasta aceptarlo', async ({ page }) => {
  const shirt = { ...JACKET, name: 'Polera', price: '10000.00' };
  const cart = await FakeCart.open(page, [cartItem(shirt, 2)]);
  const following = await cart.live(page);
  await page.goto('/carrito');
  const buy = page.getByRole('button', { name: 'Comprar' });
  await expect(buy).toBeEnabled();
  await expect.poll(following).toBe(true);

  const change = (old_price: string, new_price: string) => {
    cart.reprice(shirt.sku, new_price);
    const currencies = { old_currency: 'CLP', new_currency: 'CLP' };
    cart.send({ type: 'price_changed', sku: shirt.sku, old_price, new_price, ...currencies });
  };
  change('10000.00', '12000.00');
  await expect(
    page.getByText(
      'El precio de Polera subió de $10.000 a $12.000 desde que la agregaste. Acéptalo para continuar con la compra.',
    ),
  ).toBeVisible();
  await expect(buy).toBeDisabled();
  await page.getByRole('button', { name: 'Aceptar nuevo precio' }).click();
  await expect(buy).toBeEnabled();
  await expect(page.locator('.figure')).toHaveText('$24.000');

  change('12000.00', '10000.00');
  await expect(
    page.getByText('¡Buenas noticias! El precio de Polera bajó de $12.000 a $10.000.'),
  ).toBeVisible();
  await expect(buy).toBeDisabled();
});

test('si el precio cambia justo al comprar, sigue en el carrito con el producto marcado', async ({
  page,
}) => {
  const cart = await FakeCart.open(page, [cartItem(JACKET, 1), cartItem(BOOTS, 1)]);
  cart.beforeCheckout = () => {
    cart.reprice(BOOTS.sku, '139990.00');
  };
  await page.goto('/carrito');
  await page.getByRole('button', { name: 'Comprar' }).click();

  await expect(cartLine(page, BOOTS.name).getByText('subió de $129.990 a $139.990')).toBeVisible();
  await expect(cartLine(page, JACKET.name).locator('.notice')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Comprar' })).toBeDisabled();
  await expect(page).toHaveURL(/\/carrito$/);
});

test('si otra persona compra lo que queda, avisa cuánto queda y deja ajustar', async ({ page }) => {
  const cart = await FakeCart.open(page, [cartItem(JACKET, 3)]);
  const following = await cart.live(page);
  await page.goto('/carrito');
  await expect(page.getByRole('button', { name: 'Comprar' })).toBeEnabled();
  await expect.poll(following).toBe(true);

  cart.send({ type: 'stock_changed', sku: JACKET.sku, available: 1 });
  await expect(page.getByText('Solo queda 1 unidad; pediste 3.')).toBeVisible();
  await page.getByRole('button', { name: 'Usar 1' }).click();
  await expect(page.getByText('Solo queda 1 unidad')).toBeHidden();
  await expect(page.locator('.figure')).toHaveText('$89.990');
});

test('la compra hecha en otra pestaña no parece falta de stock', async ({ page }) => {
  const cart = await FakeCart.open(page, [cartItem(JACKET, 3)]);
  const following = await cart.live(page);
  await serveOrders(page, () => [PENDING]);
  await page.goto('/carrito');
  await expect(page.getByRole('button', { name: 'Comprar' })).toBeEnabled();
  await expect.poll(following).toBe(true);

  // La otra pestaña compra: el stock baja por esta misma compra.
  cart.orderId = PENDING.order_id;
  cart.send({ type: 'stock_changed', sku: JACKET.sku, available: 0 });

  await expect(heading(page)).toHaveText('Este carrito ya se compró');
  await expect(page.getByText('Sin stock')).toHaveCount(0);
  await page.getByRole('button', { name: 'Ver la orden' }).click();
  await expect(page).toHaveURL(new RegExp(`/ordenes/${PENDING.order_id}$`));
});

test('al comprar en una pestaña, la otra muestra la orden sin recargar', async ({
  page,
  context,
}) => {
  const cart = await FakeCart.open(page, [cartItem(JACKET, 1)]);
  await page.goto('/carrito');
  await expect(page.getByRole('button', { name: 'Comprar' })).toBeEnabled();
  const other = await context.newPage();
  await servePanel(other);
  await cart.serve(other);
  await serveOrders(other, () => [PENDING]);
  await other.goto('/carrito');
  await other.getByRole('button', { name: 'Comprar' }).click();
  await expect(other).toHaveURL(new RegExp(`/ordenes/${PENDING.order_id}$`));

  await expect(heading(page)).toHaveText('Este carrito ya se compró');
  await expect(page.getByRole('button', { name: 'Ver la orden' })).toBeVisible();
});

test('un carrito que vence lo avisa y se arma otro con los mismos productos', async ({ page }) => {
  const cart = await FakeCart.open(page, [cartItem(JACKET, 2)]);
  cart.secondsLeft = 2;
  await page.goto('/carrito');
  await expect(
    page.getByText('Tu carrito está por vencer: quedan menos de 1 minuto'),
  ).toBeVisible();

  cart.expired = true;
  await expect(heading(page)).toHaveText('Tu carrito venció por inactividad');
  cart.secondsLeft = 7200;
  await page.getByRole('button', { name: 'Armar un carrito nuevo' }).click();
  await expect(cartLine(page, JACKET.name).getByText('2', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Comprar' })).toBeEnabled();
});

for (const width of [320, 390, 768, 1366, 1920]) {
  test(`el carrito cabe en una ventana de ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    const cart = await FakeCart.open(page, [
      cartItem(JACKET, 9, '79990.00', '89990.00'),
      cartItem(PRODUCTS[3] ?? JACKET, 9),
    ]);
    cart.secondsLeft = 300;
    await page.goto('/carrito');
    await expect(page.getByText('Solo quedan 3 unidades; pediste 9.')).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBe(0);
    await page.getByRole('button', { name: 'Comprar' }).scrollIntoViewIfNeeded();
    await expect(page.getByRole('button', { name: 'Comprar' })).toBeInViewport({ ratio: 1 });
  });
}

test('se busca una orden y su línea de tiempo recibe un evento en vivo', async ({ page }) => {
  let events = [CREATED];
  await serveOrders(page, () => [PENDING]);
  await serveTimeline(page, () => events);
  let notify: (() => void) | null = null;
  await page.routeWebSocket('ws://localhost:8001/ws', (socket) => {
    socket.onMessage((data) => {
      const message = JSON.parse(String(data)) as { type: string; channel?: string };
      if (message.type === 'ping') socket.send(JSON.stringify({ type: 'pong' }));
      if (message.type !== 'subscribe' || message.channel !== 'order') return;
      // Sin confirmarla: así lo único que hace releer es el evento.
      notify = () => {
        const order_id = PENDING.order_id;
        socket.send(
          JSON.stringify({
            type: 'event',
            channel: 'order',
            order_id,
            event: { ...PAID, recorded_at: undefined, aggregate_id: order_id },
          }),
        );
      };
    });
  });
  await page.goto('/auditoria');
  const number = page.getByRole('searchbox', { name: 'Número de orden' });
  await number.fill('7f3a');
  await number.press('Enter');
  await expect(page.getByText('Ese no es un número de orden completo.')).toBeVisible();
  await number.fill(PENDING.order_id);
  await number.press('Enter');

  const items = page.getByRole('region', { name: 'Línea de tiempo' }).getByRole('listitem');
  await expect(items).toHaveCount(1);
  await expect(items.first()).toContainText('1 × Botas de trekking, 2 × Chaqueta cortaviento');
  await expect(items.first()).toContainText('OrderCreated · 30-12-2026, 12:01:07');
  await items.first().getByText('Ver detalle').press('Enter');
  await expect(items.first().locator('pre')).toContainText(CREATED.event_id);

  events = [CREATED, PAID];
  await expect.poll(() => notify).not.toBeNull();
  (notify as (() => void) | null)?.();
  await expect(items).toHaveCount(2);
  await expect(items.last()).toContainText('Pago aprobado');
  await expect(items.last()).toContainText('1 min después');
  await expect(page.getByText('Nuevo evento: Pago aprobado')).toBeAttached();
  await expect(items.first().locator('pre')).toBeVisible();
});

test('una orden sin eventos todavía lo dice con su ilustración', async ({ page }) => {
  await serveTimeline(page, () => []);
  await page.goto(`/ordenes/${PENDING.order_id}/auditoria`);
  await expect(page.getByText('Aún no hay eventos de esta orden.')).toBeVisible();
  await expect(page.locator('of-state-message img')).toHaveJSProperty('naturalWidth', 200);
});

for (const width of [320, 390, 768, 1366, 1920]) {
  test(`la auditoría cabe en una ventana de ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await serveOrders(page, () => ORDERS);
    await serveTimeline(page, () => [CREATED, PAID, REFUND]);
    const overflow = () =>
      page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
    await page.goto('/auditoria');
    await expect(page.locator('.recent a')).toHaveCount(ORDERS.length);
    expect(await overflow()).toBe(0);
    await page.locator('.recent a').first().click();
    await expect(page.locator('li h2')).toHaveCount(3);
    await expect(page.getByRole('link', { name: 'Ver la orden' })).toBeVisible();
    await page.getByText('Ver detalle').first().click();
    await expect(page.locator('pre').first()).toBeVisible();
    expect(await overflow()).toBe(0);
  });
}

test('en una ventana angosta, los filtros siguen al botón que los abre', async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 800 });
  await page.goto('/');
  await page.getByRole('button', { name: 'Filtros' }).press('Enter');
  const first = page.getByRole('radio', { name: 'Todos' });
  await expect(first).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(first).toBeFocused();
});

test('un cambio de stock en vivo llega a la tarjeta sin recargar', async ({ page }) => {
  await page.routeWebSocket('ws://localhost:8001/ws', (socket) => {
    socket.onMessage((data) => {
      const message = JSON.parse(String(data)) as { type: string; id?: string };
      if (message.type !== 'subscribe') return;
      socket.send(JSON.stringify({ type: 'subscribed', id: message.id }));
      const event = {
        event_id: 'e1',
        event_type: 'StockReserved',
        event_version: 1,
        aggregate_id: JACKET.sku,
        position: 1,
        occurred_at: '2026-12-30T12:00:00Z',
        correlation_id: null,
        payload: { quantity: 3, on_hand: 5, reserved: 5, available: 0 },
      };
      socket.send(JSON.stringify({ type: 'event', channel: 'stock', order_id: null, event }));
    });
  });
  await page.goto('/');

  await expect(card(page, JACKET.name).getByRole('button', { name: 'Sin stock' })).toBeDisabled();
  await expect(card(page, JACKET.name).locator('.count')).toHaveText(/^\s*0\s+libres, 5 apartadas/);
});

test('un cambio de precio en vivo llega a la tarjeta sin recargar', async ({ page }) => {
  await page.routeWebSocket('ws://localhost:8001/ws', (socket) => {
    socket.onMessage((data) => {
      const message = JSON.parse(String(data)) as { type: string; id?: string };
      if (message.type !== 'subscribe') return;
      socket.send(JSON.stringify({ type: 'subscribed', id: message.id }));
      const event = {
        event_id: 'e1',
        event_type: 'ProductPriceChanged',
        event_version: 1,
        aggregate_id: JACKET.sku,
        position: 1,
        occurred_at: '2026-12-30T12:00:00Z',
        correlation_id: null,
        payload: {
          sku: JACKET.sku,
          old_price: '89990',
          old_currency: 'CLP',
          new_price: '79990',
          new_currency: 'CLP',
        },
      };
      socket.send(JSON.stringify({ type: 'event', channel: 'stock', order_id: null, event }));
    });
  });
  await page.goto('/');

  const price = card(page, JACKET.name).locator('.price');
  await expect(price).toHaveText('$79.990');
  // El resalte rodea el precio aunque el nombre ocupe varias líneas: su alto es el de una (24 px).
  await card(page, JACKET.name)
    .locator('h2')
    .evaluate((name) => {
      name.style.height = '72px';
    });
  await expect(price).toHaveCSS('height', '24px');
});

for (const [state, stub, message] of [
  ['vacío', { json: [] }, 'Todavía no hay productos en el catálogo'],
  ['con error', { status: 500, json: {} }, /^No pudimos completar la operación/],
] as const) {
  test(`el catálogo ${state} lo dice con su ilustración`, async ({ page }) => {
    await page.route('http://localhost:8000/products', (route) =>
      route.fulfill({ headers, ...stub }),
    );
    await page.goto('/');

    await expect(heading(page)).toHaveText('Catálogo y stock');
    await expect(page.locator('of-state-message').getByText(message)).toBeVisible();
    await expect(page.locator('of-state-message img')).toHaveJSProperty('naturalWidth', 200);
    expect(await page.evaluate(lowContrast)).toEqual([]);
  });
}

test('Angular y las librerías se cargan una sola vez, desde el shell', async ({ page }) => {
  const shared: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (/^\/_?(angular|rxjs|tslib|orderflow)/.test(url.pathname)) shared.push(url.port);
  });
  await page.goto('/');
  await expect(heading(page)).toHaveText('Catálogo y stock');
  await openFromNav(page, 'Carrito');
  await expect(heading(page)).toHaveText('Carrito');

  expect(shared.length).toBeGreaterThan(0);
  expect(new Set(shared)).toEqual(new Set(['4200']));
});

test('con mf-carrito caído, el resto del panel funciona y el carrito muestra su error', async ({
  page,
}) => {
  await page.goto(`${DOWN_CART}/carrito`);

  await expect(heading(page)).toHaveText(VIEW_ERROR);
  await expect(page.getByRole('button', { name: 'Reintentar' })).toBeVisible();
  await expect(page).toHaveURL(`${DOWN_CART}/carrito`);

  await expectOtherViewsWork(page);
  await openFromNav(page, 'Carrito');
  await expect(heading(page)).toHaveText(VIEW_ERROR);
});

test('recargar el navegador sobre el error también vuelve a intentar', async ({ page }) => {
  await page.route('http://localhost:4202/**', (route) => route.abort());
  await page.goto('/carrito');
  await expect(heading(page)).toHaveText(VIEW_ERROR);

  await page.unroute('http://localhost:4202/**');
  await page.reload();

  await expect(heading(page)).toHaveText('Carrito');
});

test.describe('"Reintentar" abre la vista cuando el remoto vuelve', () => {
  const cases = [
    { failure: 'no responde nada', blocked: 'http://localhost:4202/**' },
    { failure: 'falla la descarga de sus rutas', blocked: /:4202\/routes-/ },
    { failure: 'falla la descarga de la página', blocked: /:4202\/cart-page-/ },
  ];
  for (const { failure, blocked } of cases) {
    test(failure, async ({ page }) => {
      await page.route(blocked, (route) => route.abort());
      await page.goto('/');
      await openFromNav(page, 'Carrito');
      await expect(heading(page)).toHaveText(VIEW_ERROR);

      await page.unroute(blocked);
      await page.getByRole('button', { name: 'Reintentar' }).click();

      await expect(heading(page)).toHaveText('Carrito');
      await expect(page).toHaveURL(/\/carrito$/);
    });
  }
});

test.describe('un remoto que no contesta no bloquea el arranque ni las demás vistas', () => {
  const cases = [
    { step: 'su índice', stuck: /:4202\/remoteEntry\.json/ },
    { step: 'sus rutas', stuck: /:4202\/routes-/ },
    { step: 'la página', stuck: /:4202\/cart-page-/ },
  ];
  for (const { step, stuck } of cases) {
    test(`se cuelga ${step}`, async ({ page }) => {
      await page.clock.install();
      await page.route(stuck, () => undefined);
      await page.goto('/');
      await expect(heading(page)).toHaveText('Catálogo y stock');

      const request = page.waitForRequest(stuck);
      await openFromNav(page, 'Carrito');
      await request;
      await expect(page.getByText('Cargando la vista…')).toBeVisible();
      await page.clock.runFor(10_000);

      await expect(heading(page)).toHaveText(VIEW_ERROR);
      await expectOtherViewsWork(page);
    });
  }
});

test('al volver atrás, una vista que ya se recuperó se abre sin mostrar el error', async ({
  page,
}) => {
  await page.route('http://localhost:4202/**', (route) => route.abort());
  await page.goto('/carrito');
  await expect(heading(page)).toHaveText(VIEW_ERROR);
  await openFromNav(page, 'Órdenes');
  await expect(heading(page)).toHaveText('Órdenes');

  await page.unroute('http://localhost:4202/**');
  await page.goBack();

  await expect(heading(page)).toHaveText('Carrito');
  await expect(page).toHaveURL(/\/carrito$/);
});

test('volver atrás también funciona después de dos vistas caídas seguidas', async ({ page }) => {
  const down = /:420[23]\//;
  await page.route(down, (route) => route.abort());
  await page.goto('/');
  for (const [view, url] of [
    ['Carrito', /\/carrito$/],
    ['Órdenes', /\/ordenes$/],
  ] as const) {
    await openFromNav(page, view);
    // El título del error es el mismo en las dos: la dirección dice cuál falló.
    await expect(page).toHaveURL(url);
    await expect(heading(page)).toHaveText(VIEW_ERROR);
  }
  await openFromNav(page, 'Auditoría');
  await expect(heading(page)).toHaveText('Auditoría');
  await page.unroute(down);

  await page.goBack();
  await expect(heading(page)).toHaveText('Órdenes');
  await page.goBack();
  await expect(heading(page)).toHaveText('Carrito');
  await expect(page).toHaveURL(/\/carrito$/);
});

test('un parámetro de la dirección no pasa por número de orden', async ({ page }) => {
  await page.goto('/auditoria?id=zzz');
  await expect(heading(page)).toHaveText('Auditoría');
});

test.describe('si el panel no puede arrancar, lo dice en la página', () => {
  const message = 'No pudimos abrir el panel.';

  test('la configuración responde con un error', async ({ page }) => {
    await page.route('**/config.json', (route) => route.fulfill({ status: 503 }));
    await page.goto('/');
    await expect(page.getByText(message)).toBeVisible();
  });

  test('la configuración no contesta', async ({ page }) => {
    await page.route('**/config.json', () => undefined);
    await page.goto('/');
    // El límite de 10 s lo cuenta el navegador: el reloj de la prueba no puede adelantarlo.
    await expect(page.getByText(message)).toBeVisible({ timeout: 25_000 });
  });
});

for (const { port, title } of [
  { port: '4201', title: 'Catálogo y stock' },
  { port: '4202', title: 'Carrito' },
  { port: '4203', title: 'Órdenes' },
  { port: '4204', title: 'Auditoría' },
]) {
  test(`el remoto del puerto ${port} también se abre solo`, async ({ page }) => {
    await page.goto(`http://localhost:${port}/`);
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(title);
  });
}
