import { inject, Injectable, signal } from '@angular/core';
import { catchError, EMPTY, firstValueFrom, forkJoin } from 'rxjs';
import { ApiError, generalMessage } from './api-error';
import type { ProductImageOut } from './generated/audit/models';
import { AuditClient } from './generated/audit/services';
import type { OrderOut, ProductOut } from './generated/orders/models';
import { OrdersClient } from './generated/orders/services';
import { productDetails } from './product-details';

/**
 * El nombre y la foto de cada producto: las líneas de una orden solo traen su SKU. Si no se pueden leer, la
 * orden se muestra igual, con el SKU y la imagen genérica.
 */
@Injectable({ providedIn: 'root' })
export class Products {
  private readonly orders = inject(OrdersClient);
  private readonly audit = inject(AuditClient);
  private readonly products = signal<ReadonlyMap<string, ProductOut> | null>(null);
  private readonly images = signal<ReadonlyMap<string, ProductImageOut | null>>(new Map());
  private readonly currentFailure = signal<string | null>(null);

  /** `null` hasta la primera lectura. */
  readonly all = this.products.asReadonly();
  readonly failure = this.currentFailure.asReadonly();

  load(): void {
    this.currentFailure.set(null);
    this.orders.listProducts().subscribe({
      next: (products) => {
        this.products.set(new Map(products.map((product) => [product.sku, product])));
      },
      error: (error: ApiError) => {
        this.currentFailure.set(generalMessage(error));
      },
    });
    productDetails(this.audit)
      .pipe(catchError(() => EMPTY))
      .subscribe((details) => {
        this.images.set(new Map(details.map(({ sku, image }) => [sku, image])));
      });
  }

  name(sku: string): string {
    return this.all()?.get(sku)?.name ?? sku;
  }

  /** Lo que lleva una orden: "Botas de trekking y 2 más". */
  title({ lines: [first, ...others] }: OrderOut): string {
    const name = this.name(first?.sku ?? '');
    return others.length === 0 ? name : `${name} y ${String(others.length)} más`;
  }

  image(sku: string): ProductImageOut | null {
    return this.images().get(sku) ?? null;
  }

  /** Lo disponible de un producto, según un aviso en vivo. */
  setAvailable(sku: string, available: number): void {
    const product = this.all()?.get(sku);
    if (product) this.products.set(new Map(this.all()).set(sku, { ...product, available }));
  }

  /**
   * Vuelve a leer el stock de estos productos. Queda como estaba el que no responde, y el que cambió
   * mientras tanto: la respuesta puede ser anterior a ese cambio.
   */
  async refresh(skus: readonly string[]): Promise<void> {
    if (skus.length === 0) return;
    const before = this.all();
    const reads = skus.map((sku) =>
      this.orders.getProduct({ sku }).pipe(catchError(() => [this.all()?.get(sku)])),
    );
    const fresh = await firstValueFrom(forkJoin(reads));
    const next = new Map(this.all());
    for (const product of fresh) {
      if (product && next.get(product.sku) === before?.get(product.sku)) {
        next.set(product.sku, product);
      }
    }
    this.products.set(next);
  }
}
