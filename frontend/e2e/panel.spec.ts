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
const PRODUCTS = [
  JACKET,
  product('AND-BOT-014', 'Botas de trekking', '129990.00', 32, 1),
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
          error: '/assets/brand/error.svg',
        },
        ...brand,
      },
    }),
  );
}

test.beforeEach(async ({ page }) => {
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
  await page.routeWebSocket('ws://localhost:8001/ws', (socket) => {
    socket.onMessage(() => {
      socket.send(JSON.stringify({ type: 'pong' }));
    });
  });
});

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
    await page.setViewportSize({ width, height: 800 });
    await page.goto('/');
    await expect(page.getByRole('img', { name: /Logo de Supercali/ })).toBeVisible();
    await expect(card(page, 'Supercali')).toBeVisible();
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
      for (const path of ['/no-existe', '/catalogo']) {
        await page.goto(path);
        await expect(page.getByRole('img', { name: 'Logo de Tienda Puerto' })).toBeVisible();
        await expect(heading(page)).toBeVisible();
        if (path === '/catalogo') await expect(card(page, JACKET.name)).toBeVisible();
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
  const search = page.getByRole('searchbox', { name: 'Buscar producto o SKU' });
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
  const name = card(page, JACKET.name).getByRole('button', { name: JACKET.name });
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

  await expect(card(page, JACKET.name).getByText('Sin stock')).toBeVisible();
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
