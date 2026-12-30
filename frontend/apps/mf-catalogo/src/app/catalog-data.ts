import { DestroyRef, inject, Injectable, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import {
  ApiError,
  AuditClient,
  CatalogProductOut,
  generalMessage,
  OrdersClient,
  Permissions,
  ProductOut,
} from '@orderflow/api';
import { Live, LiveEvent } from '@orderflow/live';
import { catchError, EMPTY, expand, Observable, reduce, startWith, Subject, switchMap } from 'rxjs';
import { CatalogItem } from './catalog-item';

/** Cuánto se resalta un dato que cambió en vivo (docs/ui-spec.md §5.1). */
export const HIGHLIGHT_MS = 2_000;
const PAGE_SIZE = 100;

/** Un ajuste enviado cuyo efecto todavía no se conoce, con el producto como estaba al enviarlo. */
export interface OpenAdjustment {
  readonly before: CatalogItem;
  /** Se espera la respuesta; si es falso, la respuesta se perdió. */
  readonly saving: boolean;
}

type Stock = Pick<ProductOut, 'on_hand' | 'reserved' | 'available'>;

/**
 * Los productos del catálogo: nombre, precio y stock de orders-inventory; foto y atributos de
 * audit-catalog. Si una de las dos falla, la otra se muestra igual. El stock sigue al día con la
 * conexión en vivo.
 */
@Injectable()
export class CatalogData {
  private readonly orders = inject(OrdersClient);
  private readonly audit = inject(AuditClient);
  private readonly live = inject(Live);
  private readonly reads = new Subject<void>();
  private readonly follows = new Subject<void>();
  /** Stock recibido en vivo desde que empezó la última lectura, que puede traer uno anterior. */
  private readonly received = new Map<string, Stock>();
  private readonly highlights = new Map<string, ReturnType<typeof setTimeout>>();

  private readonly currentProducts = signal<readonly ProductOut[] | null>(null);
  private readonly currentDetails = signal<ReadonlyMap<string, CatalogProductOut> | null>(null);
  private readonly currentFailure = signal<string | null>(null);
  private readonly upToDate = signal(false);
  private readonly failedDetails = signal(false);
  private readonly stoppedLive = signal(false);
  private readonly openAdjustments = signal<ReadonlyMap<string, OpenAdjustment>>(new Map());
  private readonly changedSkus = signal<ReadonlySet<string>>(new Set());
  private readonly lastChange = signal('');

  /** `null` hasta la primera lectura. */
  readonly products = this.currentProducts.asReadonly();
  /** Foto y atributos por SKU; `null` hasta la primera lectura. */
  readonly details = this.currentDetails.asReadonly();
  /** Por qué falló la última lectura de los productos. */
  readonly failure = this.currentFailure.asReadonly();
  /** Si la última lectura de los productos ya respondió bien. */
  readonly fresh = this.upToDate.asReadonly();
  readonly detailsFailed = this.failedDetails.asReadonly();
  /** Por SKU. Viven aquí y no en el diálogo: cerrarlo y volver a abrirlo no los olvida. */
  readonly adjustments = this.openAdjustments.asReadonly();
  /** El servidor rechazó seguir el stock: los cambios no llegan solos. */
  readonly liveStopped = this.stoppedLive.asReadonly();
  /** Productos cuya cantidad disponible cambió hace menos de `HIGHLIGHT_MS`. */
  readonly changed = this.changedSkus.asReadonly();
  /** El último cambio en palabras, para quien usa un lector de pantalla. */
  readonly announcement = this.lastChange.asReadonly();

  constructor() {
    // Una lectura nueva reemplaza a la que esté en curso: nunca queda la respuesta más antigua.
    this.reads
      .pipe(
        startWith(undefined),
        switchMap(() => this.readProducts()),
        takeUntilDestroyed(),
      )
      .subscribe((products) => {
        this.currentProducts.set(
          products.map((product) => ({ ...product, ...this.received.get(product.sku) })),
        );
        this.upToDate.set(true);
      });
    this.reads
      .pipe(
        startWith(undefined),
        switchMap(() => this.readDetails()),
        takeUntilDestroyed(),
      )
      .subscribe((details) => {
        this.currentDetails.set(new Map(details.map((product) => [product.sku, product])));
      });
    if (inject(Permissions).can('stock:read')) this.followStock();
    inject(DestroyRef).onDestroy(() => {
      this.highlights.forEach((timer) => {
        clearTimeout(timer);
      });
    });
  }

  /** Vuelve a leer las dos APIs. */
  load(): void {
    this.reads.next();
  }

  /** Registra en qué está el ajuste de un producto; `null` cuando ya se conoce su resultado. */
  track(sku: string, adjustment: OpenAdjustment | null): void {
    this.openAdjustments.update((all) => {
      const next = new Map(all);
      if (adjustment === null) next.delete(sku);
      else next.set(sku, adjustment);
      return next;
    });
  }

  /** Vuelve a pedir los cambios de stock después de un rechazo. */
  follow(): void {
    this.follows.next();
  }

  private readProducts(): Observable<readonly ProductOut[]> {
    this.received.clear();
    this.currentFailure.set(null);
    this.upToDate.set(false);
    return this.orders.listProducts().pipe(
      catchError((error: ApiError) => {
        this.currentFailure.set(generalMessage(error));
        return EMPTY;
      }),
    );
  }

  private readDetails(): Observable<readonly CatalogProductOut[]> {
    this.failedDetails.set(false);
    return this.audit.listProducts({ limit: PAGE_SIZE }).pipe(
      expand(({ next_after }) =>
        next_after === null
          ? EMPTY
          : this.audit.listProducts({ limit: PAGE_SIZE, after: next_after }),
      ),
      reduce<{ products: CatalogProductOut[] }, CatalogProductOut[]>(
        (all, { products }) => [...all, ...products],
        [],
      ),
      catchError(() => {
        this.failedDetails.set(true);
        return EMPTY;
      }),
    );
  }

  private followStock(): void {
    this.follows
      .pipe(
        startWith(undefined),
        switchMap(() => {
          this.stoppedLive.set(false);
          return this.live.stock();
        }),
        takeUntilDestroyed(),
      )
      .subscribe((update) => {
        if (update.type === 'event') this.apply(update.event);
        else if (update.type === 'reload') this.load();
        else this.stoppedLive.set(true);
      });
  }

  private apply({ aggregate_id: sku, payload }: LiveEvent): void {
    // Solo los eventos de stock traen las tres cantidades; otros del canal no son de esta parte.
    if (!('available' in payload)) return;
    const { on_hand, reserved, available } = payload as unknown as Stock;
    this.received.set(sku, { on_hand, reserved, available });

    const products = this.currentProducts();
    if (products === null) return;
    const before = products.find((product) => product.sku === sku);
    if (before === undefined) {
      // Un producto creado después de la última lectura.
      this.load();
      return;
    }
    if (before.on_hand === on_hand && before.reserved === reserved) return;
    this.currentProducts.set(
      products.map((product) =>
        product === before ? { ...product, on_hand, reserved, available } : product,
      ),
    );
    if (before.available === available) return;
    this.highlight(sku);
    this.lastChange.set(
      `${before.name}: ${String(available)} ${available === 1 ? 'disponible' : 'disponibles'}`,
    );
  }

  private highlight(sku: string): void {
    clearTimeout(this.highlights.get(sku));
    this.changedSkus.update((changed) => new Set(changed).add(sku));
    this.highlights.set(
      sku,
      setTimeout(() => {
        this.highlights.delete(sku);
        this.changedSkus.update(
          (changed) => new Set([...changed].filter((other) => other !== sku)),
        );
      }, HIGHLIGHT_MS),
    );
  }
}
