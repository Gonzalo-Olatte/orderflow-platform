import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { OrderOut, provideApi, Products } from '@orderflow/api';

const PRODUCTS = 'https://orders.test/products';
const DETAILS = 'https://audit.test/catalog/products?limit=100';
const IMAGE = { url: '/botas.webp', alt: 'Botas' };

function setup() {
  TestBed.configureTestingModule({
    providers: [
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
    ],
  });
  return { products: TestBed.inject(Products), http: TestBed.inject(HttpTestingController) };
}

const order = (...skus: string[]) => ({ lines: skus.map((sku) => ({ sku })) }) as OrderOut;

describe('Products', () => {
  it('da el nombre y la foto de cada producto, y el título de una orden', () => {
    const { products, http } = setup();
    products.load();
    http.expectOne(PRODUCTS).flush([{ sku: 'BOT', name: 'Botas', available: 9 }]);
    http.expectOne(DETAILS).flush({ products: [{ sku: 'BOT', image: IMAGE }], next_after: null });

    expect(products.name('BOT')).toBe('Botas');
    expect(products.image('BOT')).toEqual(IMAGE);
    expect(products.title(order('BOT'))).toBe('Botas');
    expect(products.title(order('BOT', 'A', 'B'))).toBe('Botas y 2 más');
    expect(products.title(order())).toBe('');
  });

  it('si no se pueden leer queda el SKU, sin foto', () => {
    const { products, http } = setup();
    products.load();
    http.expectOne(PRODUCTS).error(new ProgressEvent('error'));
    http.expectOne(DETAILS).error(new ProgressEvent('error'));

    expect(products.failure()).toBe('No hay conexión con el servidor');
    expect(products.name('BOT')).toBe('BOT');
    expect(products.image('BOT')).toBeNull();
  });

  it('al releer el stock, el que no responde queda como estaba', async () => {
    const { products, http } = setup();
    products.load();
    http.expectOne(PRODUCTS).flush([
      { sku: 'BOT', available: 9 },
      { sku: 'TAZ', available: 5 },
    ]);
    const read = products.refresh(['BOT', 'TAZ', 'X']);
    http.expectOne(`${PRODUCTS}/BOT`).flush({ sku: 'BOT', available: 1 });
    http.expectOne(`${PRODUCTS}/TAZ`).error(new ProgressEvent('error'));
    http.expectOne(`${PRODUCTS}/X`).error(new ProgressEvent('error'));
    await read;

    expect([...(products.all()?.values() ?? [])].map(({ available }) => available)).toEqual([1, 5]);
  });

  it('un producto leído después que la lista no vuelve atrás cuando ella llega', async () => {
    const { products, http } = setup();
    products.load();
    const read = products.refresh(['BOT']);
    http.expectOne(`${PRODUCTS}/BOT`).flush({ sku: 'BOT', available: 0 });
    await read;
    http.expectOne(PRODUCTS).flush([
      { sku: 'BOT', available: 9 },
      { sku: 'TAZ', available: 5 },
    ]);
    expect([...(products.all()?.values() ?? [])].map(({ available }) => available)).toEqual([0, 5]);
  });

  it('un aviso en vivo prevalece sobre una lectura que ya estaba en curso', async () => {
    const { products, http } = setup();
    products.setAvailable('BOT', 3);
    expect(products.all()).toBeNull();
    products.load();
    http.expectOne(PRODUCTS).flush([{ sku: 'BOT', available: 9 }]);
    const read = products.refresh(['BOT']);
    products.setAvailable('BOT', 2);
    http.expectOne(`${PRODUCTS}/BOT`).flush({ sku: 'BOT', available: 9 });
    await read;
    expect(products.all()?.get('BOT')?.available).toBe(2);

    // Y sobre la lista completa que se pidió antes.
    products.load();
    products.setAvailable('BOT', 0);
    http.expectOne(PRODUCTS).flush([{ sku: 'BOT', available: 2 }]);
    expect(products.all()?.get('BOT')?.available).toBe(0);

    products.setAvailable('X', 1);
    await products.refresh([]);
    expect([...(products.all()?.keys() ?? [])]).toEqual(['BOT']);
  });
});
