import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import {
  CartItemOut,
  CartOut,
  Permission,
  Permissions,
  ProductOut,
  provideApi,
} from '@orderflow/api';
import { CartUpdate, Live } from '@orderflow/live';
import { Toasts } from '@orderflow/ui';
import { Observable, Subject } from 'rxjs';
import { HOLD_MS, POLL_MS } from './cart-data';
import { routes } from './routes';

const API = 'https://orders.test';
const CART = `${API}/carts/c-1`;
const KEY = 'orderflow.cart';

function item(sku: string, name: string, quantity: number, unit = 10_000, now = unit): CartItemOut {
  return {
    sku,
    name,
    quantity,
    unit_price: `${String(unit)}.00`,
    currency: 'CLP',
    current_price: `${String(now)}.00`,
    current_currency: 'CLP',
    price_change: now === unit ? null : now > unit ? 'UP' : 'DOWN',
    subtotal: `${String(unit * quantity)}.00`,
  };
}

function cartOf(items: CartItemOut[], change: Partial<CartOut> = {}): CartOut {
  const total = items.reduce((sum, { subtotal }) => sum + Number(subtotal), 0);
  return {
    cart_id: 'c-1',
    status: 'ACTIVE',
    items,
    total: items.length > 0 ? String(total) : null,
    currency: items.length > 0 ? 'CLP' : null,
    expires_at: '',
    seconds_left: 7200,
    order_id: null,
    price_changes: items.some(({ price_change }) => price_change !== null),
    ...change,
  };
}

const SHIRT = item('POL', 'Polera', 2);
const MUG = item('TAZ', 'Tazón', 1, 5_000);
const BOTH = cartOf([SHIRT, MUG]);
const BOUGHT = cartOf([SHIRT, MUG], { status: 'CHECKED_OUT', order_id: 'o-1', seconds_left: null });
const ORDER = { order_id: 'o-1', status: 'PENDING_PAYMENT', pay_until: '2026-12-30T15:20:00Z' };

const product = (sku: string, available: number) =>
  ({ sku, name: sku, price: '1', currency: 'CLP', available }) as ProductOut;
const PLENTY = [product('POL', 9), product('TAZ', 9)];

@Component({ template: 'Otra vista' })
class Other {}

beforeAll(async () => {
  await import('./cart-page');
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

async function setup({
  saved = true,
  without = [],
}: { saved?: boolean; without?: Permission[] } = {}) {
  if (saved) {
    const items = [
      { sku: 'POL', quantity: 2 },
      { sku: 'TAZ', quantity: 1 },
    ];
    localStorage.setItem(KEY, JSON.stringify({ cart_id: 'c-1', items }));
  }
  const updates: Subject<CartUpdate>[] = [];
  const followed: string[][] = [];
  const live = {
    cart: (skus: Observable<readonly string[]>) =>
      new Observable<CartUpdate>((subscriber) => {
        const channel = new Subject<CartUpdate>();
        updates.push(channel);
        subscriber.add(channel.subscribe(subscriber));
        subscriber.add(skus.subscribe((list) => followed.push([...list])));
      }),
  };
  TestBed.configureTestingModule({
    providers: [
      provideRouter([
        { path: 'carrito', children: routes },
        { path: '**', component: Other },
      ]),
      provideApi({ ordersUrl: API, auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
      { provide: Live, useValue: live },
    ],
  });
  vi.spyOn(TestBed.inject(Permissions), 'can').mockImplementation(
    (permission) => !without.includes(permission),
  );
  const http = TestBed.inject(HttpTestingController);
  const harness = await RouterTestingHarness.create();
  const element = harness.fixture.nativeElement as HTMLElement;
  document.body.append(element);
  const settle = async (ms = 0) => {
    for (const step of [ms, 0, 0]) {
      harness.detectChanges();
      await vi.advanceTimersByTimeAsync(step);
    }
    harness.detectChanges();
  };
  await harness.navigateByUrl('/carrito');
  await settle();

  const text = (node: Element | null | undefined) => node?.textContent.replace(/\s+/g, ' ').trim();
  const find = (label: string, within: ParentNode = element) => {
    const found = [...within.querySelectorAll('button')].find(
      (one) => (one.getAttribute('aria-label') ?? text(one)) === label,
    );
    if (!found) throw new Error(`No hay un botón "${label}"`);
    return found;
  };
  const line = (name: string) => {
    const found = [...element.querySelectorAll('of-cart-line')].find(
      (one) => text(one.querySelector('h2')) === name,
    );
    if (!found) throw new Error(`No está ${name}`);
    return found;
  };
  const page = {
    element,
    http,
    settle,
    line,
    find,
    followed,
    router: TestBed.inject(Router),
    text: (selector: string, within: ParentNode = element) => text(within.querySelector(selector)),
    alerts: (name: string) =>
      [...line(name).querySelectorAll('.alert.notice span')].map((one) => text(one)),
    toasts: () =>
      TestBed.inject(Toasts)
        .visible()
        .map((toast) => toast.text),
    click: async (label: string, within?: ParentNode) => {
      const button = find(label, within);
      button.focus();
      button.click();
      await settle();
    },
    answer: async (method: string, url: string, body: object) => {
      const call = http.expectOne({ method, url });
      call.flush(body);
      await settle();
      return call.request.body as unknown;
    },
    fail: async (method: string, url: string, status: number, body: object = {}) => {
      const call = http.expectOne({ method, url });
      if (status === 0) call.error(new ProgressEvent('error'));
      else call.flush(body, { status, statusText: 'Error' });
      await settle();
    },
    products: async (products: readonly ProductOut[] = PLENTY) => {
      http.expectOne('https://audit.test/catalog/products?limit=100').flush({
        products: [{ sku: 'POL', image: { url: '/polera.webp', alt: 'Polera azul' } }],
        next_after: null,
      });
      http.expectOne(`${API}/products`).flush(products);
      await settle();
    },
    send: async (update: CartUpdate) => {
      updates.at(-1)?.next(update);
      await settle();
    },
    enter: async () => {
      await harness.navigateByUrl('/carrito');
      await settle();
    },
    leave: async () => {
      await harness.navigateByUrl('/catalogo');
      await settle();
    },
  };
  return page;
}

type Page = Awaited<ReturnType<typeof setup>>;

async function ready(cart = BOTH, products = PLENTY): Promise<Page> {
  const page = await setup();
  await page.answer('GET', CART, cart);
  await page.products(products);
  return page;
}

const stockOf = (sku: string, available: number): CartUpdate => ({
  type: 'stock_changed',
  sku,
  available,
  event_id: 'e',
  position: 1,
  occurred_at: '',
});
const PRICE: CartUpdate = {
  type: 'price_changed',
  sku: 'POL',
  event_id: 'e',
  position: 1,
  occurred_at: '',
  old_price: '10000',
  old_currency: 'CLP',
  new_price: '99999',
  new_currency: 'CLP',
};
const disabled = (button: HTMLButtonElement) =>
  button.disabled || button.getAttribute('aria-disabled') === 'true';

const UP =
  'El precio de Polera subió de $10.000 a $12.000 desde que la agregaste. Acéptalo para continuar con la compra.';
const DOWN = '¡Buenas noticias! El precio de Polera bajó de $12.000 a $10.000.';

describe('lo que muestra', () => {
  it('productos con su foto, cantidades, total y el tiempo que queda', async () => {
    const page = await setup();
    expect(page.element.querySelector('[aria-label="Cargando el carrito"]')).not.toBeNull();
    await page.answer('GET', CART, { ...BOTH, seconds_left: 6125 });
    await page.products();

    const shirt = page.line('Polera');
    expect(shirt.querySelector('img')?.alt).toBe('Polera azul');
    expect(page.text('.amount', shirt)).toBe('$20.000');
    expect(page.text('.quantity b', shirt)).toBe('2');
    expect(page.text('.figure')).toBe('$25.000');
    expect(page.text('section .muted')).toBe('Tu carrito vence en 1 h 42 min');
    expect(page.alerts('Polera')).toEqual([]);
    expect(page.followed.at(-1)).toEqual(['POL', 'TAZ']);
  });

  it('vacío lo dice y lleva al catálogo', async () => {
    const page = await setup({ saved: false });
    expect(page.text('h1')).toBe('Carrito');
    expect(page.text('of-state-message p')).toBe('Tu carrito está vacío');
    // Sin un plazo que vigilar, no le pregunta nada al servidor.
    await page.settle(POLL_MS);
    page.http.expectNone(CART);
    await page.click('Ir al catálogo');
    expect(page.router.url).toBe('/catalogo');
  });

  it('sin permiso para usarlo lo dice, y sin permiso para comprar no hay botón', async () => {
    const page = await setup({ without: ['carts:use_own'] });
    expect(page.text('of-state-message p')).toBe('Tu cuenta no puede usar el carrito.');

    TestBed.resetTestingModule();
    const buyer = await setup({ without: ['orders:create_own'] });
    await buyer.answer('GET', CART, BOTH);
    expect(buyer.line('Polera')).toBeDefined();
    expect(buyer.element.querySelector('of-buy-button')).toBeNull();
  });

  it('si no se puede leer deja reintentar, y si ya se veía lo conserva', async () => {
    const page = await setup();
    await page.fail('GET', CART, 0);
    expect(page.text('of-state-message p')).toContain('No hay conexión con el servidor');
    await page.products();
    await page.click('Reintentar');
    await page.answer('GET', CART, BOTH);
    await page.products();
    expect(page.line('Polera')).toBeDefined();

    await page.send(PRICE);
    await page.fail('GET', CART, 500);
    expect(page.text('.notices')).toContain('los datos pueden ser antiguos');
    expect(page.line('Polera')).toBeDefined();
    await page.click('Reintentar');
    await page.answer('GET', CART, BOTH);
    expect(page.text('.notices')).toBe('');
  });
});

describe('editar', () => {
  it('cambia la cantidad y quita; mientras se guarda no se envía otro cambio', async () => {
    const page = await ready();
    const shirt = page.line('Polera');
    await page.click('Agregar una unidad', shirt);
    expect(disabled(page.find('Comprar'))).toBe(true);
    await page.click('Quitar Tazón');
    const more = cartOf([{ ...SHIRT, quantity: 3 }, MUG]);
    expect(await page.answer('PUT', `${CART}/items/POL`, more)).toEqual({ quantity: 3 });
    expect(document.activeElement).toBe(page.find('Quitar Tazón'));

    await page.click('Quitar una unidad', page.line('Polera'));
    expect(await page.answer('PUT', `${CART}/items/POL`, BOTH)).toEqual({ quantity: 2 });

    await page.click('Quitar Tazón');
    await page.answer('DELETE', `${CART}/items/TAZ`, cartOf([SHIRT]));
    // El botón desapareció: el foco sigue en la vista.
    expect(document.activeElement).toBe(page.element.querySelector('h1'));
    expect(page.followed.at(-1)).toEqual(['POL']);
  });

  it('no baja de una unidad ni pasa de lo disponible', async () => {
    const page = await ready(BOTH, [product('POL', 2), product('TAZ', 9)]);
    await page.click('Quitar una unidad', page.line('Tazón'));
    await page.click('Agregar una unidad', page.line('Polera'));
    page.http.verify();
  });

  it('un producto que otra pestaña quitó se explica', async () => {
    const page = await ready();
    await page.click('Agregar una unidad', page.line('Tazón'));
    await page.fail('PUT', `${CART}/items/TAZ`, 422, { error: 'InvalidCartError', detail: 'x' });
    await page.answer('GET', CART, cartOf([SHIRT]));
    expect(page.text('.problem')).toBe('Ese producto ya no está en tu carrito');
  });

  it('un cambio que falla lo dice, y el siguiente borra el mensaje', async () => {
    const page = await ready();
    await page.click('Quitar Tazón');
    await page.fail('DELETE', `${CART}/items/TAZ`, 0);
    await page.answer('GET', CART, BOTH);
    expect(page.text('.problem')).toBe('No hay conexión con el servidor');
    await page.click('Quitar Tazón');
    expect(page.element.querySelector('.problem')).toBeNull();
    // Salir sin esperar la respuesta no rompe nada.
    await page.leave();
    await page.answer('DELETE', `${CART}/items/TAZ`, cartOf([SHIRT]));
  });
});

describe('cambio de precio', () => {
  it('uno que subió llega en vivo, bloquea la compra y se acepta el precio que se ve', async () => {
    const page = await ready();
    await page.send(PRICE);
    await page.answer('GET', CART, cartOf([item('POL', 'Polera', 2, 10_000, 12_000), MUG]));
    expect(page.alerts('Polera')).toEqual([UP]);
    expect(page.alerts('Tazón')).toEqual([]);
    expect(disabled(page.find('Comprar'))).toBe(true);
    expect(page.text('.help')).toBe('Acepta los precios nuevos para continuar');

    // Recién aparecido no se acepta: el clic podía ser para otra cosa.
    await page.click('Aceptar nuevo precio');
    page.http.expectNone(`${CART}/items/POL/price-acceptance`);
    await page.settle(HOLD_MS);
    await page.click('Aceptar nuevo precio');
    const accepted = cartOf([item('POL', 'Polera', 2, 12_000), MUG]);
    const body = await page.answer('POST', `${CART}/items/POL/price-acceptance`, accepted);

    expect(body).toEqual({ price: '12000.00' });
    expect(page.alerts('Polera')).toEqual([]);
    expect(disabled(page.find('Comprar'))).toBe(false);
  });

  it('uno que bajó también se aplica con su botón', async () => {
    const page = await ready(cartOf([item('POL', 'Polera', 1, 12_000, 10_000)]));
    expect(page.alerts('Polera')).toEqual([DOWN]);
    expect(page.find('Aplicar precio nuevo')).toBeDefined();
  });

  it('si vuelve a cambiar, la espera empieza de nuevo con el precio nuevo', async () => {
    const page = await ready();
    await page.send(PRICE);
    await page.answer('GET', CART, cartOf([item('POL', 'Polera', 2, 10_000, 12_000)]));
    await page.settle(HOLD_MS - 100);
    await page.send(PRICE);
    await page.answer('GET', CART, cartOf([item('POL', 'Polera', 2, 10_000, 13_000)]));
    await page.settle(200);
    expect(disabled(page.find('Aceptar nuevo precio'))).toBe(true);
    await page.settle(HOLD_MS);
    expect(disabled(page.find('Aceptar nuevo precio'))).toBe(false);
  });

  it('si cambió antes de aceptar, el aviso muestra el vigente y no se acepta solo', async () => {
    const page = await ready(cartOf([item('POL', 'Polera', 2, 10_000, 12_000)]));
    await page.settle(HOLD_MS);
    await page.click('Aceptar nuevo precio');
    await page.fail('POST', `${CART}/items/POL/price-acceptance`, 409, {
      error: 'CartPriceChangedError',
      changes: [{ sku: 'POL', current_price: '13000.00' }],
    });
    await page.answer('GET', CART, cartOf([item('POL', 'Polera', 2, 10_000, 13_000)]));

    expect(page.toasts()).toEqual(['El precio volvió a cambiar. Revísalo antes de aceptarlo']);
    expect(page.alerts('Polera')[0]).toContain('a $13.000');
    page.http.verify();
  });
});

describe('stock', () => {
  it('si otra persona compra y ya no alcanza, relee el carrito, avisa y ofrece ajustar', async () => {
    const page = await ready();
    await page.send(stockOf('POL', 5));
    page.http.verify();

    await page.send(stockOf('POL', 1));
    // Antes de avisar comprueba que no sea la compra de este mismo carrito.
    expect(page.alerts('Polera')).toEqual([]);
    await page.answer('GET', CART, BOTH);
    expect(page.alerts('Polera')).toEqual(['Solo queda 1 unidad; pediste 2.']);
    expect(disabled(page.find('Comprar'))).toBe(false);

    await page.click('Usar 1');
    await page.answer('PUT', `${CART}/items/POL`, cartOf([{ ...SHIRT, quantity: 1 }, MUG]));
    expect(page.alerts('Polera')).toEqual([]);
  });

  it('dice cuántas quedan, y si no queda ninguna', async () => {
    const page = await ready(cartOf([{ ...SHIRT, quantity: 3 }, MUG]));
    await page.send(stockOf('POL', 2));
    await page.answer('GET', CART, cartOf([{ ...SHIRT, quantity: 3 }, MUG]));
    expect(page.alerts('Polera')).toEqual(['Solo quedan 2 unidades; pediste 3.']);

    await page.send(stockOf('POL', 0));
    await page.answer('GET', CART, cartOf([{ ...SHIRT, quantity: 3 }, MUG]));
    expect(page.alerts('Polera')).toEqual(['Sin stock: pediste 3 y no quedan unidades.']);
    await page.send(stockOf('POL', 9));
    expect(page.alerts('Polera')).toEqual([]);
  });

  it('de un producto que ya no está en el catálogo no afirma nada, y el servidor decide', async () => {
    const page = await ready(BOTH, [product('TAZ', 9)]);
    expect(page.alerts('Polera')).toEqual([]);
    expect(disabled(page.find('Comprar'))).toBe(false);
  });

  it('si no se pudo releer el carrito no afirma que falta stock', async () => {
    const page = await ready();
    await page.send(stockOf('POL', 0));
    await page.fail('GET', CART, 500);
    expect(page.alerts('Polera')).toEqual([]);
    expect(page.text('.notices')).toContain('No pudimos actualizar tu carrito');
  });

  it('al recuperar la lectura del carrito, avisa lo que quedó sin comprobar', async () => {
    const page = await ready();
    await page.send(stockOf('POL', 0));
    await page.fail('GET', CART, 0);
    page.http.verify();
    await page.click('Reintentar');
    await page.answer('GET', CART, BOTH);
    await page.answer('GET', CART, BOTH);
    expect(page.alerts('Polera')).toEqual(['Sin stock: pediste 2 y no quedan unidades.']);
  });

  it('un aviso más nuevo reemplaza al que se estaba comprobando', async () => {
    const page = await ready();
    await page.send(stockOf('POL', 0));
    await page.send(stockOf('POL', 8));
    await page.answer('GET', CART, BOTH);
    expect(page.alerts('Polera')).toEqual([]);
  });

  it('la compra propia hecha en otra pestaña se reconoce y lleva a su orden', async () => {
    const page = await ready();
    await page.send(stockOf('POL', 0));
    await page.answer('GET', CART, BOUGHT);

    expect(page.text('h1')).toBe('Este carrito ya se compró');
    expect(page.element.textContent).not.toContain('Sin stock');
    expect(page.followed.at(-1)).toEqual([]);
    await page.settle(POLL_MS);
    page.http.expectNone(CART);
    await page.click('Ver la orden');
    expect(page.router.url).toBe('/ordenes/o-1');
  });
});

describe('conexión en vivo', () => {
  it('al activarse relee el carrito y su stock', async () => {
    const page = await ready();
    await page.send({ type: 'reload' });
    await page.answer('GET', CART, BOTH);
    page.http.expectOne(`${API}/products/POL`).flush(product('POL', 2));
    page.http.expectOne(`${API}/products/TAZ`).flush(product('TAZ', 9));
    await page.settle();
    expect(disabled(page.find('Agregar una unidad', page.line('Polera')))).toBe(true);
  });

  it('si el servidor la rechaza lo dice y deja volver a conectar', async () => {
    const page = await ready();
    await page.send({ type: 'unavailable', code: 'too_many_subscriptions' });
    expect(page.text('.notices')).toContain('no llegan en vivo');
    await page.click('Volver a conectar');
    await page.send({ type: 'reload' });
    expect(page.text('.notices')).toBe('');
  });
});

describe('vencimiento', () => {
  it('avisa bajo 10 minutos y bajo 1, y al cumplirse le pregunta al servidor', async () => {
    const page = await ready({ ...BOTH, seconds_left: 602 });
    expect(page.text('section .muted')).toBe('Tu carrito vence en 10 min');
    expect(page.element.querySelector('section .notice')).toBeNull();
    await page.settle(3_000);
    expect(page.text('section .notice')).toContain('quedan menos de 10 minutos');
    await page.settle(542_000);
    expect(page.text('section .muted')).toBe('Tu carrito vence en menos de 1 min');
    expect(page.text('section .notice')).toContain('quedan menos de 1 minuto');
    page.http.verify();

    await page.settle(58_000 + POLL_MS);
    expect(page.text('section .muted')).toBe('Venciendo…');
    await page.fail('GET', CART, 410, { error: 'CartExpiredError' });
    expect(page.text('h1')).toBe('Tu carrito venció por inactividad');
  });

  it('si vence solo, lo anuncia y el foco pasa al título', async () => {
    const page = await ready();
    page.find('Quitar Tazón').focus();
    await page.send(PRICE);
    await page.fail('GET', CART, 410, { error: 'CartExpiredError' });
    expect(page.text('.visually-hidden[role="status"]')).toBe('Tu carrito venció por inactividad');
    expect(document.activeElement).toBe(page.element.querySelector('h1'));
  });

  it('al volver a la pestaña retoma la cuenta del servidor', async () => {
    const page = await ready();
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    document.dispatchEvent(new Event('visibilitychange'));
    await page.settle();
    page.http.verify();
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event('visibilitychange'));
    await page.settle();
    await page.answer('GET', CART, { ...BOTH, seconds_left: 3600 });
    expect(page.text('section .muted')).toBe('Tu carrito vence en 1 h 0 min');
  });

  it('uno vencido ofrece armar otro con los mismos productos', async () => {
    const page = await setup();
    await page.fail('GET', CART, 410, { error: 'CartExpiredError' });
    await page.products();
    await page.click('Armar un carrito nuevo');
    expect(page.find('Armando el carrito…')).toBeDefined();
    const empty = cartOf([], { cart_id: 'c-2' });
    await page.answer('POST', `${API}/carts`, empty);
    await page.answer('POST', `${API}/carts/c-2/items`, empty);
    await page.answer('POST', `${API}/carts/c-2/items`, { ...BOTH, cart_id: 'c-2' });

    expect(page.line('Polera')).toBeDefined();
    expect(page.text('h1')).toBe('Carrito');
  });
});

describe('comprar', () => {
  it('mientras se procesa no se edita, y la orden creada se abre con su plazo', async () => {
    const page = await ready();
    await page.click('Comprar');
    expect(page.find('Procesando compra…')).toBeDefined();
    await page.click('Agregar una unidad', page.line('Polera'));
    page.http.expectNone(`${CART}/items/POL`);

    // El stock que baja es el de esta compra: ni se avisa ni se cambia de pantalla.
    await page.send(stockOf('POL', 0));
    await page.answer('GET', CART, BOUGHT);
    expect(page.alerts('Polera')).toEqual([]);
    expect(page.find('Procesando compra…')).toBeDefined();

    page.http.expectOne(`${CART}/checkout`).flush(ORDER);
    await page.settle();
    expect(page.toasts()).toEqual(['Orden creada. Págala antes de las 12:20']);
    expect(page.router.url).toBe('/ordenes/o-1');
  });

  it('espera los cambios pedidos antes de volver a la vista', async () => {
    const page = await ready();
    await page.click('Agregar una unidad', page.line('Polera'));
    await page.leave();
    await page.enter();
    expect(disabled(page.find('Comprar'))).toBe(true);
    await page.answer('PUT', `${CART}/items/POL`, cartOf([{ ...SHIRT, quantity: 3 }, MUG]));
    for (const read of page.http.match({ method: 'GET', url: CART })) read.flush(BOTH);
    await page.settle();
    expect(disabled(page.find('Comprar'))).toBe(false);
  });

  it('una compra sin resultado que sí se hizo muestra su orden al volver', async () => {
    const open = [['cart/c-1', { key: 'k', request: { cart_id: 'c-1' } }]];
    sessionStorage.setItem('orderflow.purchases', JSON.stringify(open));
    const page = await setup();
    await page.leave();
    await page.answer('GET', CART, BOUGHT);
    await page.enter();
    expect(page.text('h1')).toBe('Este carrito ya se compró');
    // Ya la vio: al volver a entrar, el carrito está vacío.
    await page.leave();
    await page.enter();
    expect(page.text('of-state-message p')).toBe('Tu carrito está vacío');
  });

  it('si no se pudo abrir la orden, el carrito comprado no se puede editar', async () => {
    const page = await ready();
    vi.spyOn(page.router, 'navigate').mockResolvedValue(false);
    await page.click('Comprar');
    page.http.expectOne(`${CART}/checkout`).flush(ORDER);
    await page.settle();
    await page.answer('GET', CART, BOUGHT);
    expect(page.text('.notice.ok a')).toBe('Ver la orden');
    await page.click('Quitar Tazón');
    page.http.expectNone(`${CART}/items/TAZ`);
  });

  it('rechazada por precio, marca los productos afectados aunque no se pueda releer', async () => {
    const page = await ready();
    await page.click('Comprar');
    await page.fail('POST', `${CART}/checkout`, 409, {
      error: 'CartPriceChangedError',
      changes: [{ sku: 'POL', current_price: '12000.00' }],
    });
    await page.fail('GET', CART, 0);

    expect(page.toasts()).toEqual(['Algunos precios cambiaron. Revísalos antes de comprar']);
    expect(page.alerts('Polera')).toEqual([UP]);
    expect(page.alerts('Tazón')).toEqual([]);
    expect(disabled(page.find('Comprar'))).toBe(true);
  });

  it('rechazada por stock, marca lo que falta; al corregirlo se borra el rechazo', async () => {
    const page = await ready();
    await page.click('Comprar');
    await page.fail('POST', `${CART}/checkout`, 409, {
      error: 'InsufficientStockError',
      detail: 'Stock insuficiente para POL',
    });
    page.http.expectOne(`${API}/products/POL`).flush(product('POL', 1));
    page.http.expectOne(`${API}/products/TAZ`).flush(product('TAZ', 9));
    await page.settle();
    // La lectura de la compra terminada y la que comprueba el stock.
    await page.answer('GET', CART, BOTH);
    for (const again of page.http.match({ method: 'GET', url: CART })) again.flush(BOTH);
    await page.settle();
    expect(page.text('of-buy-button .bad')).toBe('Stock insuficiente para POL');
    expect(page.alerts('Polera')).toEqual(['Solo queda 1 unidad; pediste 2.']);

    await page.click('Usar 1');
    expect(page.element.querySelector('of-buy-button .bad')).toBeNull();
  });
});
