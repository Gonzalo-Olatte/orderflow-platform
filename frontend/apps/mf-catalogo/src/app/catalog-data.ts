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
  Store,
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
type Price = Pick<ProductOut, 'price' | 'currency'>;
/** Lo que se resalta de un producto. */
type Part = 'stock' | 'price';

/**
 * Los productos del catálogo: nombre, precio y stock de orders-inventory; foto y atributos de
 * audit-catalog. Si una de las dos falla, la otra se muestra igual. El precio y el stock siguen al día
 * con la conexión en vivo.
 */
@Injectable()
export class CatalogData {
  private readonly orders = inject(OrdersClient);
  private readonly audit = inject(AuditClient);
  private readonly live = inject(Live);
  private readonly store = inject(Store);
  private readonly reads = new Subject<void>();
  private readonly follows = new Subject<void>();
  /** Lo recibido en vivo desde que empezó la última lectura, que puede traer un dato anterior. */
  private readonly received = new Map<string, Partial<Stock & Price>>();
  /** `position` del último cambio de precio de cada producto. Las lecturas no la borran. */
  private readonly pricePositions = new Map<string, number>();
  private readonly highlights = new Map<string, ReturnType<typeof setTimeout>>();

  private readonly currentProducts = signal<readonly ProductOut[] | null>(null);
  private readonly currentDetails = signal<ReadonlyMap<string, CatalogProductOut> | null>(null);
  private readonly currentFailure = signal<string | null>(null);
  private readonly upToDate = signal(false);
  private readonly failedDetails = signal(false);
  private readonly stoppedLive = signal(false);
  private readonly openAdjustments = signal<ReadonlyMap<string, OpenAdjustment>>(new Map());
  private readonly highlighted = signal<ReadonlySet<string>>(new Set());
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
  /** El servidor rechazó la suscripción: los cambios de precio y stock no llegan solos. */
  readonly liveStopped = this.stoppedLive.asReadonly();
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
    if (inject(Permissions).can('stock:read')) this.followChanges();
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

  /** Si el precio o la cantidad disponible cambió hace menos de `HIGHLIGHT_MS`. */
  changed(part: Part, sku: string): boolean {
    return this.highlighted().has(`${part}:${sku}`);
  }

  /** Vuelve a pedir los cambios en vivo después de un rechazo. */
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

  private followChanges(): void {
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

  private apply(event: LiveEvent): void {
    const sku = event.aggregate_id;
    const change = this.changeIn(event);
    if (change === null) return;
    this.received.set(sku, { ...this.received.get(sku), ...change });

    const products = this.currentProducts();
    if (products === null) return;
    const before = products.find((product) => product.sku === sku);
    if (before === undefined) {
      // Un producto creado después de la última lectura.
      this.load();
      return;
    }
    const after = { ...before, ...change };
    this.currentProducts.set(products.map((product) => (product === before ? after : product)));
    if (after.available !== before.available) {
      const { available } = after;
      this.highlight('stock', sku);
      this.lastChange.set(
        `${after.name}: ${String(available)} ${available === 1 ? 'disponible' : 'disponibles'}`,
      );
    }
    if (after.price !== before.price) {
      this.highlight('price', sku);
      this.lastChange.set(
        `${after.name}: ahora cuesta ${this.store.money(after.price, after.currency)}`,
      );
    }
  }

  /** Lo que cambia el evento; `null` si es un precio atrasado o si le faltan los datos. */
  private changeIn({
    event_type,
    aggregate_id: sku,
    position,
    payload,
  }: LiveEvent): Stock | Price | null {
    if (event_type === 'ProductPriceChanged') {
      const { new_price: price, new_currency: currency } = payload;
      if (typeof price !== 'string' || typeof currency !== 'string') return null;
      // Un precio cambia rara vez: si uno viejo pisara al vigente, nada lo corregiría pronto.
      if (position !== null) {
        if (position < (this.pricePositions.get(sku) ?? position)) return null;
        this.pricePositions.set(sku, position);
      }
      return { price, currency };
    }
    // Los eventos de stock son los que traen las tres cantidades.
    if (!('available' in payload)) return null;
    const { on_hand, reserved, available } = payload as unknown as Stock;
    return { on_hand, reserved, available };
  }

  private highlight(part: Part, sku: string): void {
    const key = `${part}:${sku}`;
    clearTimeout(this.highlights.get(key));
    this.highlighted.update((all) => new Set(all).add(key));
    this.highlights.set(
      key,
      setTimeout(() => {
        this.highlights.delete(key);
        this.highlighted.update((all) => new Set([...all].filter((other) => other !== key)));
      }, HIGHLIGHT_MS),
    );
  }
}
