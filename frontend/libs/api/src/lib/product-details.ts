import { EMPTY, expand, Observable, reduce } from 'rxjs';
import type { CatalogProductOut } from './generated/audit/models';
import { AuditClient } from './generated/audit/services';

const PAGE_SIZE = 100;

/** Las fotos y los atributos de todos los productos: lee las páginas de audit-catalog, una tras otra. */
export function productDetails(audit: AuditClient): Observable<readonly CatalogProductOut[]> {
  return audit.listProducts({ limit: PAGE_SIZE }).pipe(
    expand(({ next_after }) =>
      next_after === null ? EMPTY : audit.listProducts({ limit: PAGE_SIZE, after: next_after }),
    ),
    reduce<{ products: CatalogProductOut[] }, CatalogProductOut[]>(
      (all, { products }) => [...all, ...products],
      [],
    ),
  );
}
