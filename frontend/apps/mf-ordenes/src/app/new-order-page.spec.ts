import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { OrderOut, Permissions, ProductOut, provideApi, Store } from '@orderflow/api';
import { Toasts } from '@orderflow/ui';
import { routes } from './routes';

const PRODUCTS = 'https://orders.test/products';
const ORDERS = 'https://orders.test/orders';

function product(sku: string, name: string, price: string, available: number): ProductOut {
  return { sku, name, price, currency: 'CLP', on_hand: available, reserved: 0, available };
}
const TENT = product('CAR', 'Carpa', '100000.00', 5);
const MUG = product('TAZ', 'Tazón', '10000.00', 1);
const HAT = product('GOR', 'Gorro', '5000.00', 0);
const ORDER = {
  order_id: 'o-1',
  status: 'PENDING_PAYMENT',
  pay_until: '2026-12-30T15:20:00Z',
} as OrderOut;

@Component({ template: 'Detalle' })
class Detail {}

beforeAll(async () => {
  await import('./new-order-page');
});

beforeEach(() => {
  vi.useFakeTimers({ now: new Date('2026-12-30T15:00:00Z') });
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  document.body.replaceChildren();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

async function setup({ allowed = true } = {}) {
  TestBed.configureTestingModule({
    providers: [
      provideRouter([
        { path: 'ordenes/o-1', component: Detail },
        { path: 'ordenes', children: routes },
      ]),
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
    ],
  });
  vi.spyOn(TestBed.inject(Permissions), 'can').mockReturnValue(allowed);
  const http = TestBed.inject(HttpTestingController);
  const harness = await RouterTestingHarness.create();
  const element = harness.fixture.nativeElement as HTMLElement;
  document.body.append(element);
  const settle = async (ms = 0) => {
    await vi.advanceTimersByTimeAsync(ms);
    harness.detectChanges();
    await vi.advanceTimersByTimeAsync(0);
    harness.detectChanges();
  };
  await harness.navigateByUrl('/ordenes/nueva');
  await settle();

  const text = (node: Element | null | undefined) => node?.textContent.replace(/\s+/g, ' ').trim();
  const button = (label: string) => {
    const found = [...element.querySelectorAll('button')].find(
      (one) => (one.getAttribute('aria-label') ?? text(one)) === label,
    );
    if (!found) throw new Error(`No hay un botón "${label}"`);
    return found;
  };
  return {
    element,
    http,
    settle,
    button,
    text: (selector: string) => text(element.querySelector(selector)),
    texts: (selector: string) => [...element.querySelectorAll(selector)].map(text),
    toasts: () =>
      TestBed.inject(Toasts)
        .visible()
        .map((toast) => toast.text),
    load: async (products: readonly ProductOut[] = [TENT, MUG, HAT]) => {
      http.expectOne(PRODUCTS).flush(products);
      http.expectOne('https://audit.test/catalog/products?limit=100').flush({
        products: [],
        next_after: null,
      });
      await settle();
    },
    click: async (label: string) => {
      button(label).click();
      await settle();
    },
    type: async (selector: string, value: string) => {
      const input = element.querySelector<HTMLInputElement>(selector);
      if (!input) throw new Error(`No hay ${selector}`);
      input.value = value;
      input.dispatchEvent(new Event('input'));
      await settle();
    },
  };
}

type Page = Awaited<ReturnType<typeof setup>>;

/** La API rechaza la orden por stock, y el panel vuelve a leer lo que queda. */
async function reject(page: Page, ...left: ProductOut[]) {
  page.http
    .expectOne(ORDERS)
    .flush(
      { error: 'InsufficientStockError', detail: 'Stock insuficiente para CAR' },
      { status: 409, statusText: 'Conflict' },
    );
  await page.settle();
  for (const one of left) page.http.expectOne(`${PRODUCTS}/${one.sku}`).flush(one);
  await page.settle();
}

it('arma la orden, la crea y avisa hasta cuándo pagarla', async () => {
  const page = await setup();
  expect(page.text('.search [role=status]')).toBe('');
  await page.load();
  expect(page.button('Crear orden').disabled).toBe(true);
  expect(page.text('.order')).toContain('Agrega al menos un producto.');
  expect(page.button('Agregar Gorro').disabled).toBe(true);
  expect(page.texts('.search li .small')).toEqual([
    'CAR · $100.000 · 5 disponibles',
    'TAZ · $10.000 · 1 disponible',
    'GOR · $5.000 · 0 disponibles',
  ]);

  await page.type('#product-search', 'tazon');
  expect(page.texts('.search li b')).toEqual(['Tazón']);
  await page.click('Agregar Tazón');
  expect(document.activeElement?.id).toBe('quantity-TAZ');
  expect(page.text('.search [role=status]')).toBe('Ningún otro producto coincide.');
  await page.type('#product-search', '');
  await page.click('Agregar Carpa');
  await page.type('#quantity-CAR', '2');
  expect(page.texts('.order .subtotal')).toEqual(['$10.000', '$200.000']);
  expect(page.text('.sum strong')).toBe('$210.000');
  await page.click('Quitar Tazón');
  expect(document.activeElement?.id).toBe('product-search');

  await page.click('Crear orden');
  const call = page.http.expectOne(ORDERS);
  expect(call.request.body).toEqual({ items: [{ sku: 'CAR', quantity: 2 }] });
  call.flush(ORDER, { status: 201, statusText: 'Created' });
  await page.settle();

  expect(page.toasts()).toEqual(['Orden creada. Págala antes de las 12:20']);
  expect(TestBed.inject(Router).url).toBe('/ordenes/o-1');
});

it('si la orden ya estaba creada y cambió, no pide pagarla', async () => {
  const page = await setup();
  await page.load();
  await page.click('Agregar Carpa');
  await page.click('Crear orden');
  page.http
    .expectOne(ORDERS)
    .flush({ ...ORDER, status: 'CANCELLED' }, { status: 201, statusText: 'Created' });
  await page.settle();

  expect(page.toasts()).toEqual(['La orden ya estaba creada: Cancelada']);
});

it.each(['', '0', '1.5'])('con la cantidad "%s" no se puede crear', async (quantity) => {
  const page = await setup();
  await page.load();
  await page.click('Agregar Carpa');
  await page.type('#quantity-CAR', quantity);

  expect(page.button('Crear orden').disabled).toBe(true);
  const input = page.element.querySelector<HTMLInputElement>('#quantity-CAR');
  expect(input?.value).toBe(quantity);
  expect(input?.getAttribute('aria-invalid')).toBe('true');
  expect(page.text('.sum strong')).toBe('$0');
});

it('sin stock suficiente marca la línea y ofrece lo que queda', async () => {
  const page = await setup();
  await page.load([TENT, { ...MUG, available: 3 }]);
  await page.click('Agregar Carpa');
  await page.type('#quantity-CAR', '4');
  await page.click('Agregar Tazón');
  await page.click('Crear orden');
  await reject(page, { ...TENT, available: 2 }, { ...MUG, available: 0 });

  expect(page.texts('.short .notice')).toEqual([
    'Solo hay 2 disponibles. Usar 2',
    'Ya no queda stock: quítalo para continuar.',
  ]);
  expect(page.text('of-buy-button [role=alert]')).toBe('Stock insuficiente para CAR');

  await page.click('Usar 2');
  expect(document.activeElement?.id).toBe('quantity-CAR');
  await page.click('Quitar Tazón');
  expect(page.texts('.short')).toEqual([]);
  expect(page.text('of-buy-button [role=alert]')).toBe('');

  await page.click('Crear orden');
  await reject(page, { ...TENT, available: 1 });
  expect(page.texts('.short .notice')).toEqual(['Solo hay 1 disponible. Usar 1']);
});

it('otro rechazo no vuelve a leer los productos', async () => {
  const page = await setup();
  await page.load();
  await page.click('Agregar Carpa');
  await page.click('Crear orden');
  page.http
    .expectOne(ORDERS)
    .flush(
      { error: 'InvalidOrderError', detail: 'Demasiadas líneas' },
      { status: 422, statusText: 'Error' },
    );
  await page.settle();

  expect(page.text('of-buy-button [role=alert]')).toBe('Demasiadas líneas');
  page.http.expectNone(`${PRODUCTS}/CAR`);
});

it('respeta el máximo de productos de la tienda y muestra pocos resultados a la vez', async () => {
  const page = await setup();
  void TestBed.inject(Store).load();
  page.http
    .expectOne('https://orders.test/tenants/default')
    .flush({ effective_max_order_lines: 1, policies: { locale: 'es-CL' } });
  await page.load(Array.from({ length: 9 }, (_, n) => product(`P${String(n)}`, 'Vaso', '1.00', 9)));
  expect(page.texts('.search li')).toHaveLength(6);
  expect(page.text('.search p[role=status]')).toBe('Hay 3 más: escribe para acotar.');
  // Dos clics antes de que la pantalla se vuelva a dibujar.
  const [first, second] = page.element.querySelectorAll<HTMLButtonElement>('.search li button');
  first?.click();
  second?.click();
  await page.settle();

  expect(page.texts('.order li')).toHaveLength(1);
  expect(page.text('.search .notice')).toBe(
    'La orden ya tiene el máximo de 1 productos distintos.',
  );
});

it('con una orden enviada sin respuesta muestra sus líneas y no deja editarlas', async () => {
  const sent = { key: 'k-1', request: { items: [{ sku: 'CAR', quantity: 2 }] } };
  sessionStorage.setItem('orderflow.purchases', JSON.stringify([['order', sent]]));
  const page = await setup();
  page.http.expectOne(PRODUCTS).error(new ProgressEvent('error'));
  await page.settle();

  expect(page.element.querySelector('.search')).toBeNull();
  expect(page.element.querySelector<HTMLInputElement>('#quantity-CAR')?.readOnly).toBe(true);
  expect(page.texts('.order li .what')).toEqual(['CAR']);
  expect(page.text('.page > .notice span')).toContain('No pudimos leer los productos.');

  await page.click('Reintentar');
  // Hay dos "Reintentar": el primero vuelve a leer los productos.
  page.http.expectOne(PRODUCTS).error(new ProgressEvent('error'));
  await page.settle();
  [...page.element.querySelectorAll<HTMLElement>('of-buy-button button')].at(0)?.click();
  await page.settle();
  const call = page.http.expectOne(ORDERS);
  expect(call.request.headers.get('Idempotency-Key')).toBe('k-1');
  call.flush(
    { error: 'InsufficientStockError', detail: 'Sin stock' },
    { status: 409, statusText: 'Conflict' },
  );
  await page.settle();
  page.http.expectOne(`${PRODUCTS}/CAR`).error(new ProgressEvent('error'));
  await page.settle();

  expect(page.text('of-buy-button [role=alert]')).toBe('Sin stock');
  expect(page.texts('.short')).toEqual([]);
  expect(page.button('Quitar CAR')).toBeDefined();
});

it('quien no puede crear órdenes lo ve al entrar', async () => {
  const page = await setup({ allowed: false });

  expect(page.text('.notice')).toBe('Tu cuenta no puede crear órdenes.');
  expect(page.element.querySelector('of-buy-button')).toBeNull();
});
