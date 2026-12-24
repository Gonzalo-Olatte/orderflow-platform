import { HttpRequest, HttpResponse } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import {
  ApiError,
  apiErrorInterceptor,
  AuditClient,
  generalMessage,
  OrdersClient,
  provideApi,
  REQUEST_TIMEOUT_MS,
} from '@orderflow/api';
import { firstValueFrom, throwError } from 'rxjs';

interface Product {
  sku: string;
}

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

describe('clientes de las APIs', () => {
  afterEach(() => {
    TestBed.inject(HttpTestingController).verify();
  });

  it('cada cliente llama a su servicio y devuelve la respuesta', async () => {
    const { orders, audit, http } = setup();

    const product = firstValueFrom(orders.request<Product>('GET', '/products/MUG-1'));
    const page = firstValueFrom(
      audit.request<Product[]>('GET', '/catalog/products', undefined, { params: { limit: 100 } }),
    );
    http.expectOne('https://orders.test/products/MUG-1').flush({ sku: 'MUG-1' });
    http.expectOne('https://audit.test/catalog/products?limit=100').flush([]);

    expect(await product).toEqual({ sku: 'MUG-1' });
    expect(await page).toEqual([]);
  });

  it('envía el cuerpo, la Idempotency-Key y el tiempo máximo de espera', async () => {
    const { orders, http } = setup();

    const order = firstValueFrom(
      orders.request('POST', '/orders', { lines: [] }, { idempotencyKey: 'clave-1' }),
    );
    const { request, flush } = testRequest(http, 'https://orders.test/orders');
    flush({});
    await order;

    expect(request.method).toBe('POST');
    expect(request.body).toEqual({ lines: [] });
    expect(request.headers.get('Idempotency-Key')).toBe('clave-1');
    expect(request.timeout).toBe(REQUEST_TIMEOUT_MS);
  });

  it('no envía Idempotency-Key si no se la piden', async () => {
    const { orders, http } = setup();

    const products = firstValueFrom(orders.request('GET', '/products'));
    const { request, flush } = testRequest(http, 'https://orders.test/products');
    flush([]);
    await products;

    expect(request.headers.has('Idempotency-Key')).toBe(false);
  });

  it('entrega los errores con el código y el detalle de la API', async () => {
    const { orders, http } = setup();
    const body = { error: 'CartPriceChangedError', detail: 'Cambió un precio', changes: [] };

    const checkout = firstValueFrom(orders.request('POST', '/carts/1/checkout'));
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

    const timeline = firstValueFrom(audit.request('GET', '/orders/1/timeline'));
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

  it('informa estado 0 si no hubo respuesta', async () => {
    const { orders, http } = setup();

    const products = firstValueFrom(orders.request('GET', '/products'));
    http.expectOne('https://orders.test/products').error(new ProgressEvent('error'));

    await expect(products).rejects.toMatchObject({ status: 0, code: null });
  });
});

describe('apiErrorInterceptor', () => {
  it('no toca un error que no viene de HTTP', async () => {
    const bug = new TypeError('error de programación');
    const result = apiErrorInterceptor(new HttpRequest('GET', '/'), () => throwError(() => bug));

    await expect(firstValueFrom(result)).rejects.toBe(bug);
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

function testRequest(http: HttpTestingController, url: string) {
  const call = http.expectOne(url);
  return {
    request: call.request,
    flush: (body: object) => {
      call.event(new HttpResponse({ body }));
    },
  };
}
