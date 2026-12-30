import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import {
  ApiError,
  MAX_ATTEMPTS,
  OrderOut,
  provideApi,
  purchaseMessage,
  Purchases,
} from '@orderflow/api';

const ORDER = { order_id: 'o-1', status: 'PENDING_PAYMENT' } as OrderOut;
const CART = { cart_id: 'c-1' };
const CHECKOUT = 'https://orders.test/carts/c-1/checkout';
const IN_PROGRESS = 'IdempotencyKeyInProgressError';

/** Como al abrir o recargar el panel: servicios nuevos, y lo guardado en la pestaña sigue ahí. */
function start() {
  TestBed.resetTestingModule();
  TestBed.configureTestingModule({
    providers: [
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
    ],
  });
  return { purchases: TestBed.inject(Purchases), http: TestBed.inject(HttpTestingController) };
}

type Http = HttpTestingController;
const sent = (http: Http, url = CHECKOUT) => http.expectOne(url);
const keyOf = (call: ReturnType<typeof sent>) => call.request.headers.get('Idempotency-Key');

/** Responde el envío en curso con un error y entrega su clave. */
function fail(http: Http, status: number, error: string | null, retryAfter?: string) {
  const call = sent(http);
  call.flush(error && { error, detail: `Detalle de ${error}` }, {
    status,
    statusText: 'Error',
    headers: retryAfter === undefined ? {} : { 'Retry-After': retryAfter },
  });
  return keyOf(call);
}

function lose(http: Http) {
  const call = sent(http);
  call.error(new ProgressEvent('error'));
  return keyOf(call);
}

function accept(http: Http) {
  const call = sent(http);
  call.flush(ORDER, { status: 201, statusText: 'Created' });
  return keyOf(call);
}

const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

/** Comprueba que el siguiente envío sale justo al cumplirse la espera, y no antes. */
async function resendsAfter(http: Http, ms: number) {
  await wait(ms - 1);
  http.expectNone(CHECKOUT);
  await wait(1);
}

describe('Purchases', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    sessionStorage.clear();
    localStorage.clear();
  });

  afterEach(() => {
    TestBed.inject(HttpTestingController).verify();
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('varios clics seguidos son un solo envío', async () => {
    const { purchases, http } = start();

    const first = purchases.send(CART);
    const second = purchases.send(CART);
    expect(second).toBe(first);
    expect(purchases.open(CART)?.reply).toBe(first);
    accept(http);

    expect(await first).toEqual({ status: 'created', order: ORDER });
    expect(purchases.open(CART)).toBeUndefined();
  });

  it('cada compra lleva su propia clave', async () => {
    const { purchases, http } = start();

    const first = purchases.send(CART);
    const key = accept(http);
    await first;
    const second = purchases.send(CART);

    expect(accept(http)).not.toBe(key);
    await second;
  });

  it('compra dos carritos y una orden a la vez sin mezclarlos', async () => {
    const { purchases, http } = start();
    const order = { items: [{ sku: 'MUG-1', quantity: 2 }] };

    void purchases.send(CART);
    void purchases.send({ cart_id: 'c-2' });
    void purchases.send(order);
    const calls = [
      sent(http),
      sent(http, 'https://orders.test/carts/c-2/checkout'),
      sent(http, 'https://orders.test/orders'),
    ];

    expect(new Set(calls.map(keyOf)).size).toBe(3);
    expect(calls[2]?.request.body).toEqual(order);
    calls[2]?.flush(ORDER);
    await wait(0);
    expect(purchases.open(order)).toBeUndefined();
    expect(purchases.open(CART)).toBeDefined();
    calls[0]?.flush(ORDER);
    calls[1]?.flush(ORDER);
  });

  it('si la compra sigue en curso, espera lo que pide la API y repite con la misma clave', async () => {
    const { purchases, http } = start();

    const result = purchases.send(CART);
    const key = fail(http, 409, IN_PROGRESS, '3');
    await resendsAfter(http, 3000);

    expect(accept(http)).toBe(key);
    expect(await result).toEqual({ status: 'created', order: ORDER });
  });

  it('no espera más de 10 segundos, aunque la API pida más', async () => {
    const { purchases, http } = start();

    void purchases.send(CART);
    fail(http, 409, IN_PROGRESS, '3600');
    await resendsAfter(http, 10_000);

    accept(http);
  });

  it('se corta la red, la compra sigue en curso y al final llega: una sola clave', async () => {
    const { purchases, http } = start();

    const result = purchases.send(CART);
    const keys = [lose(http)];
    await resendsAfter(http, 1000);
    keys.push(fail(http, 409, IN_PROGRESS)); // sin Retry-After
    await resendsAfter(http, 2000);
    keys.push(fail(http, 503, null, '9')); // solo se obedece el de una compra en curso
    await resendsAfter(http, 4000);
    keys.push(accept(http));

    expect(new Set(keys).size).toBe(1);
    expect(await result).toEqual({ status: 'created', order: ORDER });
  });

  it('una respuesta ilegible no dice si la orden se creó', async () => {
    const { purchases, http } = start();

    const result = purchases.send(CART);
    sent(http).error(new ProgressEvent('load'), { status: 200, statusText: 'OK' });
    await wait(1000);
    accept(http);

    expect(await result).toMatchObject({ status: 'created' });
  });

  it('al agotar los envíos la compra queda abierta, y repetirla usa la misma clave', async () => {
    const { purchases, http } = start();
    const order = { items: [{ sku: 'MUG-1', quantity: 2 }] };
    const url = 'https://orders.test/orders';

    const result = purchases.send(order);
    const keys: unknown[] = [];
    for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
      const call = sent(http, url);
      keys.push(keyOf(call));
      call.error(new ProgressEvent('error'));
      await wait(10_000);
    }
    http.expectNone(url);
    expect(await result).toEqual({ status: 'unknown' });
    expect(purchases.open(order)?.reply).toBeNull();

    // La pantalla cambió sus líneas: se repite lo que se envió, no lo nuevo.
    const again = purchases.send({ items: [{ sku: 'CAP-1', quantity: 1 }] });
    const call = sent(http, url);
    keys.push(keyOf(call));
    expect(call.request.body).toEqual(order);
    call.flush(ORDER);

    expect(new Set(keys).size).toBe(1);
    expect(await again).toEqual({ status: 'created', order: ORDER });
  });

  it('cambiar las líneas mientras se envía no cambia lo que se repite', async () => {
    const { purchases, http } = start();
    const line = { sku: 'MUG-1', quantity: 2 };
    const url = 'https://orders.test/orders';

    void purchases.send({ items: [line] });
    sent(http, url).error(new ProgressEvent('error'));
    line.quantity = 9;
    await wait(1000);

    const call = sent(http, url);
    expect(call.request.body).toEqual({ items: [{ sku: 'MUG-1', quantity: 2 }] });
    call.flush(ORDER);
  });

  it.each([
    [409, 'InsufficientStockError'],
    [409, 'CartPriceChangedError'],
    [409, 'InvalidCartStateError'],
    [410, 'CartExpiredError'],
    [404, 'ProductNotFoundError'],
    [404, 'CartNotFoundError'],
    [422, 'InvalidOrderError'],
  ])('un rechazo %i %s termina la compra, también al repetirla', async (status, code) => {
    const { purchases, http } = start();

    const first = purchases.send(CART);
    const key = fail(http, status, code);
    expect(await first).toMatchObject({ status: 'rejected', error: { status, code } });
    expect(purchases.open(CART)).toBeUndefined();

    const second = purchases.send(CART);
    expect(fail(http, 409, IN_PROGRESS, '1')).not.toBe(key);
    await wait(1000);
    fail(http, status, code);
    expect(await second).toMatchObject({ status: 'rejected', error: { status, code } });
  });

  it.each([
    [400, 'InvalidIdempotencyKeyError'],
    [422, 'IdempotencyKeyReusedError'],
  ])('un error del panel (%i %s) queda en la consola', async (status, code) => {
    const log = vi.spyOn(console, 'error').mockReturnValue();
    const { purchases, http } = start();

    const result = purchases.send(CART);
    fail(http, status, code);

    expect(await result).toMatchObject({ status: 'rejected' });
    expect(log).toHaveBeenCalledWith(expect.objectContaining({ code }));
  });

  it.each([
    [403, null],
    [429, 'TooManyRequests'],
    [503, 'ServiceUnavailable'],
  ])('un %i %s solo es definitivo en el primer envío', async (status, code) => {
    const { purchases, http } = start();

    const first = purchases.send(CART);
    fail(http, status, code);
    expect(await first).toMatchObject({ status: 'rejected' });

    const second = purchases.send(CART);
    const key = lose(http);
    await wait(1000);
    fail(http, status, code);
    await wait(2000);
    expect(accept(http)).toBe(key);
    expect(await second).toMatchObject({ status: 'created' });
  });

  it('recargar la página conserva la clave y los datos de una compra sin resultado', async () => {
    const before = start();
    void before.purchases.send(CART);
    const key = keyOf(sent(before.http));

    const { purchases, http } = start();
    expect(purchases.open(CART)?.reply).toBeNull();
    const result = purchases.send(CART);
    // El envío anterior pudo llegar: un 403 no dice que la orden no exista.
    expect(fail(http, 403, null)).toBe(key);
    await wait(1000);
    expect(accept(http)).toBe(key);
    await result;

    expect(start().purchases.open(CART)).toBeUndefined();
  });

  it.each(['{', '{}', '[1]'])('ignora un registro guardado que no se entiende: %s', (text) => {
    sessionStorage.setItem('orderflow.purchases', text);

    expect(start().purchases.open(CART)).toBeUndefined();
  });

  it('con el almacenamiento bloqueado también compra una sola vez', async () => {
    const blocked = () => {
      throw new DOMException('bloqueado', 'SecurityError');
    };
    vi.stubGlobal('sessionStorage', { getItem: blocked, setItem: blocked });
    const { purchases, http } = start();

    const result = purchases.send(CART);
    void purchases.send(CART);
    accept(http);

    expect(await result).toMatchObject({ status: 'created' });
  });
});

describe('Purchases.keyOf', () => {
  const REMEMBERED = 'orderflow.order-keys';

  beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('recuerda con qué clave se creó cada orden, también al volver otro día', async () => {
    const { purchases, http } = start();
    const result = purchases.send(CART);
    const key = accept(http);
    await result;
    expect(purchases.keyOf('o-1')).toBe(key);
    expect(purchases.keyOf('o-2')).toBeUndefined();

    sessionStorage.clear();
    expect(start().purchases.keyOf('o-1')).toBe(key);
  });

  it('guarda las últimas 100, cada orden una vez', async () => {
    const before = Array.from({ length: 100 }, (_, n) => [`o-${String(n)}`, `k-${String(n)}`]);
    localStorage.setItem(REMEMBERED, JSON.stringify([...before, ['o-100', 'k-100']]));
    const { purchases, http } = start();

    const result = purchases.send(CART);
    const key = accept(http);
    await result;

    expect(purchases.keyOf('o-1')).toBe(key);
    expect(purchases.keyOf('o-99')).toBe('k-99');
    expect(purchases.keyOf('o-100')).toBeUndefined();
    expect(JSON.parse(localStorage.getItem(REMEMBERED) ?? '')).toHaveLength(100);
  });

  it.each(['{', '{}'])('ignora un registro que no se entiende: %s', (text) => {
    localStorage.setItem(REMEMBERED, text);

    expect(start().purchases.keyOf('o-1')).toBeUndefined();
  });

  it('con el almacenamiento bloqueado compra igual, sin recordar la clave', async () => {
    const blocked = () => {
      throw new DOMException('bloqueado', 'SecurityError');
    };
    vi.stubGlobal('localStorage', { getItem: blocked, setItem: blocked });
    const { purchases, http } = start();

    const result = purchases.send(CART);
    accept(http);

    expect(await result).toMatchObject({ status: 'created' });
    expect(purchases.keyOf('o-1')).toBeUndefined();
  });
});

describe('purchaseMessage', () => {
  const GENERAL = 'No pudimos completar la operación. Intenta de nuevo en unos segundos.';

  it.each([
    [400, 'InvalidIdempotencyKeyError', 'No pudimos enviar la orden'],
    [
      422,
      'IdempotencyKeyReusedError',
      'Ya se creó una orden con este envío; revisa tus órdenes antes de crear otra',
    ],
    [409, 'CartPriceChangedError', 'Algunos precios cambiaron. Revísalos antes de comprar'],
    [410, 'CartExpiredError', 'Tu carrito venció por inactividad'],
    [404, 'CartNotFoundError', 'No encontramos el carrito'],
    [422, 'InvalidCartError', 'Tu carrito está vacío'],
    [409, 'InvalidCartStateError', 'Este carrito ya se compró'],
    [404, 'ProductNotFoundError', 'No encontramos el producto'],
    [422, 'InvalidRequestError', 'Revisa los datos ingresados'],
    [409, 'InsufficientStockError', 'detalle'],
    [422, 'InvalidOrderError', 'detalle'],
    [503, 'ServiceUnavailable', 'La tienda todavía no está disponible.'],
    [403, null, GENERAL],
  ])('%i %s', (status, code, message) => {
    expect(purchaseMessage(new ApiError(status, code, 'detalle', null))).toBe(message);
  });

  it('sin detalle usa el mensaje general', () => {
    expect(purchaseMessage(new ApiError(422, null, null, null))).toBe(GENERAL);
  });
});
