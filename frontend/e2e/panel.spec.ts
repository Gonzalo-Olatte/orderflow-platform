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
  page.getByRole('navigation', { name: 'Principal' }).getByRole('link', { name: link }).click();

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

test('un remoto que no contesta no bloquea el arranque ni las demás vistas', async ({ page }) => {
  await page.clock.install();
  await page.route('http://localhost:4202/**', () => undefined);
  await page.goto('/');
  await expect(heading(page)).toHaveText('Catálogo y stock');

  const request = page.waitForRequest('http://localhost:4202/remoteEntry.json');
  await openFromNav(page, 'Carrito');
  await request;
  await page.clock.runFor(10_000);

  await expect(heading(page)).toHaveText(VIEW_ERROR);
  await expectOtherViewsWork(page);
});

test('si el panel no puede arrancar, lo dice en la página', async ({ page }) => {
  await page.route('**/config.json', (route) => route.fulfill({ status: 503 }));
  await page.goto('/');

  await expect(page.getByText('No pudimos abrir el panel.')).toBeVisible();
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
