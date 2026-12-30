import { HttpErrorResponse, HttpRequest } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import {
  ApiError,
  apiErrorInterceptor,
  AuditClient,
  generalMessage,
  newIdempotencyKey,
  OrderOut,
  OrdersClient,
  Permissions,
  PERMISSIONS,
  provideApi,
  REQUEST_TIMEOUT_MS,
} from '@orderflow/api';
import { firstValueFrom, throwError } from 'rxjs';

function setup() {
  TestBed.configureTestingModule({
    providers: [
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
    ],
  });
  return {
    orders: TestBed.inject(OrdersClient),
    audit: TestBed.inject(AuditClient),
    http: TestBed.inject(HttpTestingController),
  };
}

const ORDER = { order_id: 'o-1', status: 'PENDING_PAYMENT', total: '9990' } as OrderOut;

describe('clientes generados', () => {
  afterEach(() => {
    TestBed.inject(HttpTestingController).verify();
  });

  it('cada cliente llama a su servicio y devuelve la respuesta', async () => {
    const { orders, audit, http } = setup();

    const cart = firstValueFrom(orders.getCart({ cart_id: 'c/1' }));
    const page = firstValueFrom(audit.listProducts({ limit: 100, after: 'MUG-1' }));
    http.expectOne('https://orders.test/carts/c%2F1').flush({ cart_id: 'c/1' });
    http
      .expectOne('https://audit.test/catalog/products?after=MUG-1&limit=100')
      .flush({ products: [], next_after: null });

    expect((await cart).cart_id).toBe('c/1');
    expect(await page).toEqual({ products: [], next_after: null });
  });

  it('pide órdenes en varios estados repitiendo el parámetro', async () => {
    const { orders, http } = setup();

    const page = firstValueFrom(
      orders.listOrders({ status: ['DELIVERED', 'CANCELLED'], after: 'o-1' }),
    );
    http
      .expectOne('https://orders.test/orders?status=DELIVERED&status=CANCELLED&after=o-1')
      .flush({ orders: [ORDER], next_after: null });

    expect(await page).toEqual({ orders: [ORDER], next_after: null });
  });

  it('envía el cuerpo y la Idempotency-Key, y entrega las cabeceras de la respuesta', async () => {
    const { orders, http } = setup();
    const body = { items: [{ sku: 'MUG-1', quantity: 2 }] };

    const created = firstValueFrom(
      orders.createOrder$Response({ 'Idempotency-Key': 'clave-1', body }),
    );
    const call = http.expectOne({ method: 'POST', url: 'https://orders.test/orders' });
    call.flush(ORDER, {
      status: 201,
      statusText: 'Created',
      headers: { 'Idempotent-Replayed': 'true' },
    });

    expect(call.request.body).toEqual(body);
    expect(call.request.headers.get('Idempotency-Key')).toBe('clave-1');
    const response = await created;
    expect(response.body).toEqual(ORDER);
    expect(response.headers.get('Idempotent-Replayed')).toBe('true');
  });

  it('ninguna petición espera sin límite', () => {
    const { orders, http } = setup();

    orders.listProducts().subscribe();

    const { request } = http.expectOne('https://orders.test/products');
    expect(request.timeout).toBe(REQUEST_TIMEOUT_MS);
  });

  it('entrega los errores con el código y el detalle de la API', async () => {
    const { orders, http } = setup();
    const body = { error: 'CartPriceChangedError', detail: 'Cambió un precio', changes: [] };

    const checkout = firstValueFrom(orders.checkout({ cart_id: '1', 'Idempotency-Key': 'k' }));
    http
      .expectOne('https://orders.test/carts/1/checkout')
      .flush(body, { status: 409, statusText: 'Conflict' });

    const error = await checkout.catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 409,
      code: 'CartPriceChangedError',
      detail: 'Cambió un precio',
      body,
      message: 'HTTP 409 CartPriceChangedError',
    });
  });

  it.each([
    ['texto', 'Bad gateway'],
    ['sin cuerpo', null],
    ['campos de otro tipo', { error: 1, detail: {} }],
  ])('acepta una respuesta de error que no es de la API: %s', async (_case, body) => {
    const { audit, http } = setup();

    const timeline = firstValueFrom(audit.orderTimeline({ order_id: '1' }));
    http
      .expectOne('https://audit.test/orders/1/timeline')
      .flush(body, { status: 502, statusText: 'Bad Gateway' });

    await expect(timeline).rejects.toMatchObject({
      status: 502,
      code: null,
      detail: null,
      message: 'HTTP 502',
    });
  });

  it.each([
    ['2', 2],
    [null, null],
    ['Wed, 30 Dec 2026 12:00:00 GMT', null],
  ])('entrega los segundos de Retry-After: %s', async (header, retryAfter) => {
    const { orders, http } = setup();

    const products = firstValueFrom(orders.listProducts());
    http.expectOne('https://orders.test/products').flush(null, {
      status: 409,
      statusText: 'Conflict',
      headers: header === null ? {} : { 'Retry-After': header },
    });

    await expect(products).rejects.toMatchObject({ retryAfter });
  });

  it('informa estado 0 si no hubo respuesta', async () => {
    const { orders, http } = setup();

    const products = firstValueFrom(orders.listProducts());
    http.expectOne('https://orders.test/products').error(new ProgressEvent('error'));

    await expect(products).rejects.toMatchObject({ status: 0, code: null });
  });
});

describe('newIdempotencyKey', () => {
  it('da una clave distinta cada vez, con el formato que acepta la API', () => {
    const keys = Array.from({ length: 100 }, newIdempotencyKey);

    expect(new Set(keys).size).toBe(keys.length);
    expect(keys.filter((key) => !/^[!-~]{1,255}$/.test(key))).toEqual([]);
  });

  it('no necesita HTTPS', () => {
    const randomUUID = vi.spyOn(crypto, 'randomUUID');

    newIdempotencyKey();

    expect(randomUUID).not.toHaveBeenCalled();
    randomUUID.mockRestore();
  });
});

describe('apiErrorInterceptor', () => {
  it.each([
    ['un error de HTTP pasa a ApiError', new HttpErrorResponse({ status: 500 }), ApiError],
    ['un error de programación no cambia', new TypeError('error de programación'), TypeError],
  ])('%s', async (_case, thrown, expected) => {
    const result = apiErrorInterceptor(new HttpRequest('GET', '/'), () => throwError(() => thrown));

    await expect(firstValueFrom(result)).rejects.toBeInstanceOf(expected);
  });
});

describe('Permissions', () => {
  it('habilita todas las acciones mientras no haya inicio de sesión', () => {
    const permissions = TestBed.inject(Permissions);

    expect(PERMISSIONS.filter((permission) => !permissions.can(permission))).toEqual([]);
  });
});

describe('generalMessage', () => {
  it.each([
    [0, null, 'No hay conexión con el servidor'],
    [422, 'InvalidRequestError', 'Revisa los datos ingresados'],
    [503, 'ServiceUnavailable', 'La tienda todavía no está disponible.'],
    [500, null, 'No pudimos completar la operación. Intenta de nuevo en unos segundos.'],
  ])('estado %i con error %s', (status, code, message) => {
    expect(generalMessage(new ApiError(status, code, 'detalle interno', null))).toBe(message);
  });
});
