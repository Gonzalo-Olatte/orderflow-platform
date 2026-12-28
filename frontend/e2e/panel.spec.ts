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
test.beforeEach(async ({ page }) => {
  const headers = { 'Access-Control-Allow-Origin': '*' };
  await page.route('http://localhost:8001/tenants/default/brand', (route) =>
    route.fulfill({
      headers,
      json: {
        display_name: 'Tienda Puerto',
        scheme: 'light',
        colors: { primary: '#1F3A5F', on_primary: '#FFFFFF' },
        icons: {
          logo: '/assets/brand/orderflow-logo.svg',
          favicon: '/assets/brand/orderflow-favicon.png',
        },
      },
    }),
  );
  await page.route('http://localhost:8000/tenants/default', (route) =>
    route.fulfill({
      headers,
      json: { currency: 'CLP', policies: { locale: 'es-CL', timezone: 'America/Santiago' } },
    }),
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
  await expect(bar.getByRole('button', { name: 'En vivo' })).toBeVisible();

  await bar.getByRole('button', { name: 'Mi cuenta' }).click();
  await expect(bar.getByRole('button', { name: 'Claro' })).toHaveAttribute('aria-pressed', 'true');
  await bar.getByRole('button', { name: 'Oscuro' }).click();
  await page.keyboard.press('Escape');
  await expect(bar.getByRole('button', { name: 'Oscuro' })).toBeHidden();

  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-scheme', 'dark');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(23, 18, 13)');
});

for (const width of [320, 390, 768, 1366]) {
  test(`la barra cabe en una ventana de ${String(width)} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await page.goto('/');
    await page.getByRole('button', { name: 'Mi cuenta' }).click();
    await expect(page.getByRole('heading', { name: 'Mis datos' })).toBeInViewport({ ratio: 1 });
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBe(0);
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
