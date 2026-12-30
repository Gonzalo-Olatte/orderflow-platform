import { inject, Injectable, signal } from '@angular/core';
import { catchError, EMPTY, firstValueFrom, forkJoin, of } from 'rxjs';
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
  /** De qué momento es lo que se sabe de cada producto: cuándo se pidió la lectura o llegó el aviso. */
  private readonly known = new Map<string, number>();
  private moment = 0;
  private readonly currentFailure = signal<string | null>(null);

  /** `null` hasta la primera lectura. */
  readonly all = this.products.asReadonly();
  readonly failure = this.currentFailure.asReadonly();

  load(): void {
    this.currentFailure.set(null);
    const asked = ++this.moment;
    this.orders.listProducts().subscribe({
      next: (products) => {
        this.merge(products, asked, new Map());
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
    if (product) this.merge([{ ...product, available }], ++this.moment, new Map(this.all()));
  }

  /**
   * Vuelve a leer el stock de estos productos. Queda como estaba el que no responde, y el que cambió
   * mientras tanto: la respuesta puede ser anterior a ese cambio.
   */
  async refresh(skus: readonly string[]): Promise<void> {
    if (skus.length === 0) return;
    const asked = ++this.moment;
    const reads = skus.map((sku) =>
      this.orders.getProduct({ sku }).pipe(catchError(() => of(null))),
    );
    const fresh = await firstValueFrom(forkJoin(reads));
    this.merge(
      fresh.filter((product) => product !== null),
      asked,
      new Map(this.all()),
    );
  }

  /** Pone en `next` cada producto leído, salvo que ya se sepa algo más nuevo de él. */
  private merge(fresh: readonly ProductOut[], asked: number, next: Map<string, ProductOut>): void {
    for (const product of fresh) {
      const { sku } = product;
      const newer = (this.known.get(sku) ?? 0) > asked ? this.all()?.get(sku) : undefined;
      if (newer === undefined) this.known.set(sku, asked);
      next.set(sku, newer ?? product);
    }
    this.products.set(next);
  }
}
