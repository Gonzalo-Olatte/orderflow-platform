import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { AuditClient, hasWords, productDetails, provideApi } from '@orderflow/api';

it('reúne los productos de todas las páginas de audit-catalog', () => {
  TestBed.configureTestingModule({
    providers: [
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
    ],
  });
  const http = TestBed.inject(HttpTestingController);
  const read = vi.fn();
  productDetails(TestBed.inject(AuditClient)).subscribe(read);
  const page = 'https://audit.test/catalog/products';

  http.expectOne(`${page}?limit=100`).flush({ products: [{ sku: 'A' }], next_after: 'A' });
  expect(read).not.toHaveBeenCalled();
  http.expectOne(`${page}?after=A&limit=100`).flush({ products: [{ sku: 'B' }], next_after: null });

  expect(read).toHaveBeenCalledExactlyOnceWith([{ sku: 'A' }, { sku: 'B' }]);
});

it.each([
  ['', true],
  ['TAZON 018', true],
  ['tazón botas', false],
])('buscar "%s" en "Tazón enlozado AND-TAZ-018": %s', (query, found) => {
  expect(hasWords('Tazón enlozado AND-TAZ-018', query)).toBe(found);
});
