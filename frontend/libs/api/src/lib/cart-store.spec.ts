import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { ApiError, cartMessage, CartOut, CartStore, provideApi, Purchases } from '@orderflow/api';

const CARTS = 'https://orders.test/carts';
const KEY = 'orderflow.cart';

type Lines = Readonly<Record<string, number>>;

function cartOf(lines: Lines, change: Partial<CartOut> = {}): CartOut {
  const items = Object.entries(lines).map(([sku, quantity]) => ({
    sku,
    name: sku,
    quantity,
    unit_price: '1000.00',
    currency: 'CLP',
    current_price: '1000.00',
    current_currency: 'CLP',
    price_change: null,
    subtotal: String(1000 * quantity),
  }));
  return {
    cart_id: 'c-1',
    status: 'ACTIVE',
    items,
    total: null,
    currency: 'CLP',
    expires_at: '',
    seconds_left: 7200,
    order_id: null,
    price_changes: false,
    ...change,
  };
}

const remember = (lines: Lines, cart_id = 'c-1') => {
  const items = Object.entries(lines).map(([sku, quantity]) => ({ sku, quantity }));
  localStorage.setItem(KEY, JSON.stringify({ cart_id, items }));
};
const notify = (key: string) => window.dispatchEvent(new StorageEvent('storage', { key }));
const saved = () => JSON.parse(localStorage.getItem(KEY) ?? 'null') as unknown;

function start() {
  TestBed.configureTestingModule({
    providers: [
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
    ],
  });
  const http = TestBed.inject(HttpTestingController);
  const cart = TestBed.inject(CartStore);
  /** Deja que salga la petición siguiente. */
  const settle = async () => {
    TestBed.tick();
    await new Promise((resolve) => setTimeout(resolve));
    TestBed.tick();
  };
  const answer = async (method: string, path: string, body: CartOut) => {
    await settle();
    const call = http.expectOne({ method, url: CARTS + path });
    call.flush(body);
    await settle();
    return call.request.body as unknown;
  };
  const fail = async (method: string, path: string, status: number, body: object | null = {}) => {
    await settle();
    const call = http.expectOne({ method, url: CARTS + path });
    if (status === 0) call.error(new ProgressEvent('error'));
    else call.flush(body, { status, statusText: 'Error' });
    await settle();
  };
  return {
    http,
    cart,
    settle,
    answer,
    fail,
    open: async (lines: Lines) => {
      remember(lines);
      notify(KEY);
      await answer('GET', '/c-1', cartOf(lines));
    },
  };
}

/** Lo que pasó con una operación, para esperarla después de responder sus peticiones. */
const outcome = (operation: Promise<unknown>) =>
  operation.then(
    (value) => ({ value }),
    (error: unknown) => ({ code: (error as ApiError).code, status: (error as ApiError).status }),
  );

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  TestBed.inject(HttpTestingController).verify();
  vi.restoreAllMocks();
});

describe('leer el carrito', () => {
  it('sin uno guardado no pide nada', async () => {
    const { cart, settle } = start();
    await cart.load();
    await settle();

    expect(cart.cart()).toBeNull();
    expect(cart.unread()).toBe(false);
    expect(cart.units()).toBe(0);
    expect(cart.readAt()).toBe(0);
    expect(cart.quantityOf('A')).toBe(0);
  });

  it('muestra el guardado, y varios avisos seguidos lo leen una sola vez', async () => {
    remember({ A: 2, B: 1 });
    const { cart, answer } = start();
    expect(cart.unread()).toBe(true);
    void cart.load();
    void cart.load();
    await answer('GET', '/c-1', cartOf({ A: 2, B: 1 }));

    expect(cart.units()).toBe(3);
    expect(cart.quantityOf('A')).toBe(2);
    expect(cart.quantityOf('X')).toBe(0);
    expect(cart.readAt()).toBeGreaterThan(0);
  });

  it('si no se puede leer lo dice, y la lectura siguiente borra el problema', async () => {
    remember({ A: 1 });
    const { cart, fail, answer } = start();
    void cart.load();
    await fail('GET', '/c-1', 0);
    expect(cart.failure()).toBe('No hay conexión con el servidor');
    expect(cart.unread()).toBe(true);

    void cart.load();
    await answer('GET', '/c-1', cartOf({ A: 1 }));
    expect(cart.failure()).toBeNull();
  });

  it('uno que no existe se olvida', async () => {
    remember({ A: 1 });
    const { cart, fail } = start();
    void cart.load();
    await fail('GET', '/c-1', 404, { error: 'CartNotFoundError' });

    expect(cart.unread()).toBe(false);
    expect(saved()).toBeNull();
  });

  it('un 404 que no es de la API no lo olvida: puede ser un intermediario', async () => {
    remember({ A: 1 });
    const { cart, fail } = start();
    void cart.load();
    await fail('GET', '/c-1', 404, null);

    expect(cart.unread()).toBe(true);
    expect(cart.failure()).toMatch(/^No pudimos completar/);
    expect(saved()).toMatchObject({ cart_id: 'c-1' });
  });

  it('uno que venció vacío se olvida', async () => {
    remember({});
    const { cart, fail } = start();
    void cart.load();
    await fail('GET', '/c-1', 410, { error: 'CartExpiredError' });

    expect(cart.expired()).toBe(false);
    expect(saved()).toBeNull();
  });

  it('sin poder usar el almacenamiento funciona igual hasta recargar', async () => {
    localStorage.setItem(KEY, '{');
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('bloqueado');
    });
    const { cart, answer } = start();
    expect(cart.unread()).toBe(false);
    const adding = cart.add('A', 1);
    await answer('POST', '', cartOf({}));
    await answer('POST', '/c-1/items', cartOf({ A: 1 }));

    expect(await adding).toBe('added');
    expect(cart.units()).toBe(1);
  });
});

describe('cambiar el carrito', () => {
  it('el primer producto crea el carrito, y los siguientes se suman a ese', async () => {
    const { cart, answer } = start();
    const first = cart.add('A', 2);
    await answer('POST', '', cartOf({}));
    expect(await answer('POST', '/c-1/items', cartOf({ A: 2 }))).toEqual({ sku: 'A', quantity: 2 });
    expect(await first).toBe('added');
    expect(saved()).toEqual({
      cart_id: 'c-1',
      items: [{ sku: 'A', quantity: 2, unit_price: '1000.00' }],
    });

    const second = cart.add('B', 1);
    await answer('POST', '/c-1/items', cartOf({ A: 2, B: 1 }));
    expect(await second).toBe('added');
    expect(cart.units()).toBe(3);
  });

  it('cambia cantidades, quita y acepta el precio que se le entrega', async () => {
    const { cart, open, answer } = start();
    await open({ A: 1, B: 1 });

    void cart.setQuantity('A', 3);
    expect(await answer('PUT', '/c-1/items/A', cartOf({ A: 3, B: 1 }))).toEqual({ quantity: 3 });
    void cart.remove('B');
    await answer('DELETE', '/c-1/items/B', cartOf({ A: 3 }));
    void cart.acceptPrice('A', '1200.00');
    const body = await answer('POST', '/c-1/items/A/price-acceptance', cartOf({ A: 3 }));

    expect(body).toEqual({ price: '1200.00' });
    expect(cart.units()).toBe(3);
  });

  it('los cambios esperan a la lectura en curso: su respuesta no los pisa', async () => {
    const { cart, http, open, settle, answer } = start();
    await open({ A: 1 });
    void cart.load();
    void cart.setQuantity('A', 5);
    await settle();
    http.expectNone({ method: 'PUT', url: `${CARTS}/c-1/items/A` });
    await answer('GET', '/c-1', cartOf({ A: 1 }));
    await answer('PUT', '/c-1/items/A', cartOf({ A: 5 }));

    expect(cart.quantityOf('A')).toBe(5);
  });

  it('un cambio rechazado relee el carrito y entrega el error', async () => {
    const { cart, open, fail, answer } = start();
    await open({ A: 1 });
    const change = outcome(cart.setQuantity('A', 2));
    await fail('PUT', '/c-1/items/A', 422, { error: 'InvalidCartError' });
    await answer('GET', '/c-1', cartOf({ B: 1 }));

    expect(await change).toEqual({ code: 'InvalidCartError', status: 422 });
    expect(cart.quantityOf('B')).toBe(1);
  });

  it('si venció al cambiarlo recuerda sus productos, también al recargar', async () => {
    const { cart, open, fail } = start();
    await open({ A: 1 });
    const change = outcome(cart.remove('A'));
    await fail('DELETE', '/c-1/items/A', 410, { error: 'CartExpiredError' });
    await fail('GET', '/c-1', 410, { error: 'CartExpiredError' });

    expect(await change).toEqual({ value: undefined });
    expect(cart.expired()).toBe(true);
    expect(cart.units()).toBe(0);
    expect(saved()).toMatchObject({ cart_id: 'c-1', items: [{ sku: 'A', quantity: 1 }] });
    // Un cambio que ya estaba pedido no se envía.
    await cart.setQuantity('A', 2);
  });

  it('un precio que volvió a cambiar queda marcado aunque no se pueda releer', async () => {
    const { cart, open, fail } = start();
    await open({ A: 1, B: 1, C: 1, D: 1 });
    const change = outcome(cart.acceptPrice('A', '1200.00'));
    const changes = [
      { sku: 'A', current_price: '1300' },
      { sku: 'B', current_price: '900' },
      { sku: 'C', current_price: '1000' },
    ];
    await fail('POST', '/c-1/items/A/price-acceptance', 409, {
      error: 'CartPriceChangedError',
      changes,
    });
    await fail('GET', '/c-1', 500);

    expect(await change).toEqual({ code: 'CartPriceChangedError', status: 409 });
    const items = cart.cart()?.items.map(({ price_change }) => price_change);
    expect(items).toEqual(['UP', 'DOWN', null, null]);
    expect(cart.cart()?.price_changes).toBe(true);
  });

  it('sin carrito no hay precios que marcar', () => {
    const { cart } = start();
    cart.markChanges(new ApiError(409, 'CartPriceChangedError', null, { changes: [] }));
    expect(cart.cart()).toBeNull();
  });
});

describe('una respuesta perdida', () => {
  it('no da por fallido un cambio que sí se aplicó', async () => {
    const { cart, open, fail, answer } = start();
    await open({ A: 1, B: 1 });
    const repriced = cartOf({ A: 3 });
    const items = repriced.items.map((item) => ({ ...item, unit_price: '1200' }));
    for (const [change, method, path, after] of [
      [() => cart.setQuantity('A', 3), 'PUT', '/c-1/items/A', cartOf({ A: 3, B: 1 })],
      [() => cart.remove('B'), 'DELETE', '/c-1/items/B', cartOf({ A: 3 })],
      [
        () => cart.acceptPrice('A', '1200.00'),
        'POST',
        '/c-1/items/A/price-acceptance',
        { ...repriced, items },
      ],
    ] as const) {
      const done = outcome(change());
      await fail(method, path, 0);
      await answer('GET', '/c-1', after);
      expect(await done).toEqual({ value: undefined });
    }
  });

  it.each([
    [0, 200],
    [504, 200],
    [500, 0],
  ])('si no se sabe si se agregó lo dice (%i, relectura %i)', async (status, reading) => {
    const { cart, open, fail, answer } = start();
    await open({ A: 1 });
    const adding = cart.add('A', 2);
    await fail('POST', '/c-1/items', status);
    if (reading === 200) await answer('GET', '/c-1', cartOf({ A: 1 }));
    else await fail('GET', '/c-1', 0);

    expect(await adding).toBe('unknown');
  });
});

describe('agregar cuando algo falla', () => {
  it('si se perdió la respuesta pero se agregó, no lo da por fallido', async () => {
    const { cart, open, fail, answer } = start();
    await open({ A: 1 });
    const adding = cart.add('A', 2);
    await fail('POST', '/c-1/items', 0);
    await answer('GET', '/c-1', cartOf({ A: 3 }));

    expect(await adding).toBe('added');
  });

  it('si no se agregó entrega el error', async () => {
    const { cart, open, fail, answer } = start();
    await open({ A: 1 });
    const adding = outcome(cart.add('A', 2));
    await fail('POST', '/c-1/items', 500);
    await answer('GET', '/c-1', cartOf({ A: 1 }));

    expect(await adding).toEqual({ code: null, status: 500 });
  });

  it('con el carrito guardado sin leer lo lee antes, y si no puede no arma otro', async () => {
    remember({ A: 1 });
    const { cart, fail, answer } = start();
    const lost = outcome(cart.add('B', 1));
    await fail('GET', '/c-1', 0);
    expect(await lost).toEqual({ code: null, status: 0 });
    expect(saved()).toEqual({ cart_id: 'c-1', items: [{ sku: 'A', quantity: 1 }] });

    const adding = cart.add('B', 1);
    await answer('GET', '/c-1', cartOf({ A: 1 }));
    await answer('POST', '/c-1/items', cartOf({ A: 1, B: 1 }));
    expect(await adding).toBe('added');
  });

  it('a uno que venció se le arma otro con lo que tenía', async () => {
    const { cart, open, fail, answer } = start();
    await open({ A: 1, B: 4 });
    const adding = cart.add('A', 2);
    await fail('POST', '/c-1/items', 410, { error: 'CartExpiredError' });
    await fail('GET', '/c-1', 410, { error: 'CartExpiredError' });
    await answer('POST', '', cartOf({}, { cart_id: 'c-2' }));
    expect(await answer('POST', '/c-2/items', cartOf({}, { cart_id: 'c-2' }))).toEqual({
      sku: 'B',
      quantity: 4,
    });
    const last = await answer('POST', '/c-2/items', cartOf({ B: 4, A: 3 }, { cart_id: 'c-2' }));

    expect(last).toEqual({ sku: 'A', quantity: 3 });
    expect(await adding).toBe('renewed');
    expect(cart.expired()).toBe(false);
    expect(cart.units()).toBe(7);
  });
});

describe('armar uno nuevo', () => {
  it('si falla a la mitad conserva el vencido, y se repite desde cero', async () => {
    remember({ A: 1, B: 2 });
    const { cart, fail, answer } = start();
    void cart.load();
    await fail('GET', '/c-1', 410, { error: 'CartExpiredError' });
    const broken = outcome(cart.renew());
    await answer('POST', '', cartOf({}, { cart_id: 'c-2' }));
    await answer('POST', '/c-2/items', cartOf({ A: 1 }, { cart_id: 'c-2' }));
    await fail('POST', '/c-2/items', 0);
    expect(await broken).toEqual({ code: null, status: 0 });
    expect(cart.expired()).toBe(true);

    void cart.renew();
    await answer('POST', '', cartOf({}, { cart_id: 'c-3' }));
    await answer('POST', '/c-3/items', cartOf({ A: 1 }, { cart_id: 'c-3' }));
    await answer('POST', '/c-3/items', cartOf({ A: 1, B: 2 }, { cart_id: 'c-3' }));

    expect(cart.id()).toBe('c-3');
    expect(cart.units()).toBe(3);
    // Un segundo clic ya no tiene nada que armar.
    await cart.renew();
  });
});

describe('la compra', () => {
  it('al terminar relee el carrito: ya comprado deja de contar y de estar guardado', async () => {
    const { cart, open, settle, http, answer } = start();
    await open({ A: 2 });
    const purchase = TestBed.inject(Purchases).send({ cart_id: 'c-1' });
    await settle();
    expect(cart.purchase()).toBeDefined();
    const adding = cart.add('B', 1);
    expect(await adding).toBe('locked');

    http.expectOne(`${CARTS}/c-1/checkout`).flush({ order_id: 'o-1' });
    await purchase;
    const bought = cartOf({ A: 2 }, { status: 'CHECKED_OUT', order_id: 'o-1', seconds_left: null });
    await answer('GET', '/c-1', bought);

    expect(cart.bought()).toBe(true);
    expect(cart.units()).toBe(0);
    expect(cart.quantityOf('A')).toBe(0);
    expect(saved()).toBeNull();
    await cart.remove('A');

    const next = cart.add('B', 1);
    await answer('POST', '', cartOf({}, { cart_id: 'c-2' }));
    await answer('POST', '/c-2/items', cartOf({ B: 1 }, { cart_id: 'c-2' }));
    expect(await next).toBe('added');
  });

  it('avisa mientras queda un cambio sin terminar, aunque falle', async () => {
    const { cart, open, fail, answer } = start();
    await open({ A: 1 });
    expect(cart.changing()).toBe(false);
    void cart.setQuantity('A', 2);
    const failing = outcome(cart.setQuantity('A', 3));
    await answer('PUT', '/c-1/items/A', cartOf({ A: 2 }));
    expect(cart.changing()).toBe(true);
    await fail('PUT', '/c-1/items/A', 500);
    await answer('GET', '/c-1', cartOf({ A: 2 }));
    await failing;
    expect(cart.changing()).toBe(false);
  });

  it('una compra sin resultado que sí se hizo se conserva hasta que el cliente la ve', async () => {
    const open = [['cart/c-1', { key: 'k', request: { cart_id: 'c-1' } }]];
    sessionStorage.setItem('orderflow.purchases', JSON.stringify(open));
    remember({ A: 1 });
    const { cart, answer } = start();
    void cart.load();
    await answer('GET', '/c-1', cartOf({ A: 1 }, { order_id: 'o-1' }));

    cart.dismissBought(false);
    expect(cart.cart()?.order_id).toBe('o-1');
    cart.dismissBought(true);
    expect(cart.cart()).toBeNull();
  });

  it('si aquí se rechazó y otra pestaña lo compró después, se conserva hasta que el cliente lo ve', async () => {
    const { cart, open, settle, http, answer } = start();
    await open({ A: 1 });
    void TestBed.inject(Purchases).send({ cart_id: 'c-1' });
    await settle();
    http
      .expectOne(`${CARTS}/c-1/checkout`)
      .flush({ error: 'InsufficientStockError' }, { status: 409, statusText: 'x' });
    await answer('GET', '/c-1', cartOf({ A: 1 }));
    void cart.load();
    await answer('GET', '/c-1', cartOf({ A: 1 }, { order_id: 'o-1' }));

    cart.dismissBought(false);
    expect(cart.bought()).toBe(true);
  });

  it('solo deja de mostrar uno comprado, y no mientras la compra sigue en camino', async () => {
    const { cart, open, settle, http, answer } = start();
    await open({ A: 2 });
    cart.dismissBought(true);
    expect(cart.units()).toBe(2);

    void TestBed.inject(Purchases).send({ cart_id: 'c-1' });
    await settle();
    void cart.load();
    await answer('GET', '/c-1', cartOf({ A: 2 }, { order_id: 'o-1' }));
    cart.dismissBought(true);
    expect(cart.bought()).toBe(true);

    http.expectOne(`${CARTS}/c-1/checkout`).flush({ order_id: 'o-1' });
    await settle();
    // La compra terminó en esta pestaña: el cliente ya vio el resultado.
    cart.dismissBought(false);
    expect(cart.cart()).toBeNull();
  });
});

describe('otra pestaña', () => {
  it('sigue el carrito que guardó la otra', async () => {
    const { cart, open, answer } = start();
    await open({ A: 1 });
    remember({ B: 2 }, 'c-9');
    notify(KEY);
    await answer('GET', '/c-9', cartOf({ B: 2 }, { cart_id: 'c-9' }));
    expect(cart.quantityOf('B')).toBe(2);

    notify('otra-cosa');
  });

  it('si armó un carrito mientras se armaba este, se agrega al de ella', async () => {
    const { cart, answer } = start();
    const adding = cart.add('A', 1);
    await answer('POST', '', cartOf({}));
    remember({ B: 2 }, 'c-9');
    await answer('POST', '/c-1/items', cartOf({ A: 1 }));
    await answer('GET', '/c-9', cartOf({ B: 2 }, { cart_id: 'c-9' }));
    const both = cartOf({ A: 1, B: 2 }, { cart_id: 'c-9' });
    expect(await answer('POST', '/c-9/items', both)).toEqual({ sku: 'A', quantity: 1 });

    expect(await adding).toBe('added');
    expect(cart.id()).toBe('c-9');
    expect(cart.units()).toBe(3);
  });

  it('si renovó el vencido y no se puede leer, no se arma otro encima', async () => {
    remember({ A: 1 });
    const { cart, fail } = start();
    void cart.load();
    await fail('GET', '/c-1', 410, { error: 'CartExpiredError' });
    remember({ A: 1, B: 2 }, 'c-9');
    notify(KEY);
    await fail('GET', '/c-9', 0);

    expect(cart.expired()).toBe(false);
    expect(cart.unread()).toBe(true);
    await cart.renew();
    expect(saved()).toMatchObject({ cart_id: 'c-9' });
  });

  it('si reemplaza el carrito mientras se lee para agregar, se agrega al nuevo', async () => {
    remember({ A: 1 });
    const { cart, settle, http, answer } = start();
    const adding = cart.add('B', 1);
    await settle();
    remember({ C: 2 }, 'c-9');
    notify(KEY);
    http.expectOne(`${CARTS}/c-1`).flush(cartOf({ A: 1 }));
    await answer('GET', '/c-9', cartOf({ C: 2 }, { cart_id: 'c-9' }));
    const both = cartOf({ C: 2, B: 1 }, { cart_id: 'c-9' });
    await answer('POST', '/c-9/items', both);
    await answer('GET', '/c-9', both);

    expect(await adding).toBe('added');
    expect(cart.units()).toBe(3);
  });

  it('si el carrito que armó no se puede leer, no lo pierde', async () => {
    const { cart, answer, fail } = start();
    const adding = outcome(cart.add('A', 1));
    await answer('POST', '', cartOf({}));
    remember({ B: 2 }, 'c-9');
    await answer('POST', '/c-1/items', cartOf({ A: 1 }));
    await fail('GET', '/c-9', 0);

    expect(await adding).toEqual({ code: null, status: 0 });
    expect(saved()).toMatchObject({ cart_id: 'c-9' });
  });

  it.each([
    ['comprado', 200, { ...cartOf({ A: 1 }), order_id: 'o-1' }],
    ['que ya no existe', 404, { error: 'CartNotFoundError' }],
  ])('leer uno %s no borra el que ella acaba de empezar', async (_, status, body) => {
    const { cart, open, settle, http, answer } = start();
    await open({ A: 1 });
    void cart.load();
    await settle();
    remember({ B: 2 }, 'c-9');
    notify(KEY);
    http.expectOne(`${CARTS}/c-1`).flush(body, { status, statusText: 'x' });
    await answer('GET', '/c-9', cartOf({ B: 2 }, { cart_id: 'c-9' }));

    expect(cart.quantityOf('B')).toBe(2);
    expect(saved()).toMatchObject({ cart_id: 'c-9' });
  });

  it('se entera de que aquí se aceptó un precio: cambia lo guardado', async () => {
    const { cart, open, answer } = start();
    await open({ A: 1 });
    const before = localStorage.getItem(KEY);
    const accepted = cartOf({ A: 1 });
    void cart.acceptPrice('A', '1200.00');
    await answer('POST', '/c-1/items/A/price-acceptance', {
      ...accepted,
      items: accepted.items.map((item) => ({ ...item, unit_price: '1200.00' })),
    });
    expect(localStorage.getItem(KEY)).not.toBe(before);
  });

  it('muestra las cantidades que cambió la otra en el mismo carrito', async () => {
    const { cart, open, answer } = start();
    await open({ A: 1 });
    remember({ A: 4 });
    notify(KEY);
    await answer('GET', '/c-1', cartOf({ A: 4 }));
    expect(cart.quantityOf('A')).toBe(4);
  });

  it('reconoce que la otra lo compró', async () => {
    const { cart, open, answer } = start();
    await open({ A: 1 });
    localStorage.removeItem(KEY);
    notify(KEY);
    await answer('GET', '/c-1', cartOf({ A: 1 }, { order_id: 'o-1' }));
    expect(cart.bought()).toBe(true);
  });
});

it('el mensaje de un rechazo explica solo lo que está escrito para el cliente', () => {
  start();
  const message = (status: number, code: string | null, detail: string | null) =>
    cartMessage(new ApiError(status, code, detail, null));

  expect(message(422, 'InvalidCartError', 'El carrito admite hasta 150')).toBe(
    'El carrito admite hasta 150',
  );
  expect(message(422, 'InvalidRequestError', 'field required')).toBe('Revisa los datos ingresados');
  expect(message(422, null, null)).toMatch(/^No pudimos completar/);
  expect(message(500, null, 'traza')).toMatch(/^No pudimos completar/);
});
