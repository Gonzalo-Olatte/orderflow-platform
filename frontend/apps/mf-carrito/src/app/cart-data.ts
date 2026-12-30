import { computed, DestroyRef, effect, inject, Injectable, signal, untracked } from '@angular/core';
import { takeUntilDestroyed, toObservable } from '@angular/core/rxjs-interop';
import { CartItemOut, CartStore, ProductOut, Products } from '@orderflow/api';
import { Live } from '@orderflow/live';
import { filter, fromEvent, interval, startWith, Subject, switchMap } from 'rxjs';

/** Cada cuánto se relee un carrito cuyo plazo ya se cumplió: que venció lo dice el servidor. */
export const POLL_MS = 5_000;
/** Cuánto espera "Aceptar" desde que el aviso muestra un precio: nadie acepta uno que no alcanzó a leer. */
export const HOLD_MS = 1_000;

/** Un producto del carrito con lo que se sabe de su stock. */
export interface Line extends CartItemOut {
  /** `null` si no se conoce. */
  readonly available: number | null;
  readonly short: boolean;
}

/** El carrito abierto en la vista: sus cambios en vivo, su stock y su cuenta regresiva. */
@Injectable()
export class CartData {
  private readonly cart = inject(CartStore);
  private readonly products = inject(Products);
  private readonly live = inject(Live);
  private readonly follows = new Subject<void>();
  private readonly now = signal(0);
  private readonly stoppedLive = signal(false);
  private readonly held = signal<ReadonlySet<string>>(new Set());
  /** El stock que ya se puede mostrar. */
  private readonly stock = signal<ReadonlyMap<string, ProductOut> | null>(null);

  readonly lines = computed(() =>
    (this.cart.cart()?.items ?? []).map((item): Line => {
      const available = this.stock()?.get(item.sku)?.available ?? null;
      return { ...item, available, short: available !== null && available < item.quantity };
    }),
  );
  /** Lo que queda antes de que venza, contado desde la última lectura; `null` si ya no vence. */
  readonly secondsLeft = computed(() => {
    const left = this.cart.cart()?.seconds_left ?? null;
    const elapsed = Math.max(0, this.now() - this.cart.readAt());
    return left === null ? null : Math.max(0, left - Math.floor(elapsed / 1_000));
  });
  /** Los cambios de precio y de stock no llegan solos. */
  readonly liveStopped = this.stoppedLive.asReadonly();

  private readonly skus = computed(
    () => (this.cart.bought() ? [] : this.lines().map(({ sku }) => sku)),
    { equal: (one, other) => one.join() === other.join() },
  );

  constructor() {
    this.cart.dismissBought(false);
    // Al salir ya lo vio: la próxima vez empieza con el carrito vacío.
    inject(DestroyRef).onDestroy(() => {
      this.cart.dismissBought(true);
    });
    this.load();
    this.follow$().subscribe((update) => {
      this.stoppedLive.set(update.type === 'unavailable');
      if (update.type === 'stock_changed') {
        this.products.setAvailable(update.sku, update.available);
      } else if (update.type !== 'unavailable') {
        // El precio se lee de la API y no del aviso: uno atrasado no puede pisar al vigente.
        void this.cart.load();
        if (update.type === 'reload') this.refreshStock();
      }
    });
    effect(() => {
      const products = this.products.all();
      // También al recuperarse de una lectura fallida: lo que falta quedó sin comprobar.
      this.cart.failure();
      untracked(() => void this.confirm(products));
    });
    this.holdNewPrices();

    interval(1_000)
      .pipe(takeUntilDestroyed())
      .subscribe(() => {
        this.now.set(performance.now());
      });
    interval(POLL_MS)
      .pipe(
        filter(() => this.secondsLeft() === 0),
        takeUntilDestroyed(),
      )
      .subscribe(() => void this.cart.load());
    // Con el equipo suspendido el reloj se detiene: al volver a la pestaña se retoma el del servidor.
    fromEvent(document, 'visibilitychange')
      .pipe(
        filter(() => !document.hidden),
        takeUntilDestroyed(),
      )
      .subscribe(() => void this.cart.load());
  }

  load(): void {
    void this.cart.load();
    this.products.load();
  }

  /** Vuelve a pedir los cambios en vivo después de un rechazo. */
  follow(): void {
    this.follows.next();
  }

  refreshStock(): void {
    void this.products.refresh(this.skus());
  }

  /** El precio del aviso acaba de aparecer o de cambiar: todavía no se puede aceptar. */
  holds(sku: string): boolean {
    return this.held().has(sku);
  }

  private follow$() {
    const skus = toObservable(this.skus);
    return this.follows.pipe(
      startWith(undefined),
      switchMap(() => this.live.cart(skus)),
      takeUntilDestroyed(),
    );
  }

  /**
   * Antes de decir que el stock no alcanza se relee el carrito: puede faltar porque este mismo carrito ya
   * se compró, por ejemplo en otra pestaña (docs/ui-spec.md §5.2).
   */
  private async confirm(products: ReadonlyMap<string, ProductOut> | null): Promise<void> {
    const short = this.lines().some(
      ({ sku, quantity }) => (products?.get(sku)?.available ?? quantity) < quantity,
    );
    if (short && this.cart.failure() === null) await this.cart.load();
    const outdated = products !== this.products.all();
    if (outdated || (short && this.cart.failure() !== null)) return;
    this.stock.set(products);
  }

  private holdNewPrices(): void {
    const shown = new Map<string, string | null>();
    effect(() => {
      for (const { sku, price_change, current_price } of this.lines()) {
        const price = price_change && current_price;
        if (price !== null && price !== shown.get(sku)) this.hold(sku, price, shown);
        shown.set(sku, price);
      }
    });
  }

  private hold(sku: string, price: string, shown: ReadonlyMap<string, string | null>): void {
    this.held.update((held) => new Set(held).add(sku));
    setTimeout(() => {
      // Si volvió a cambiar, espera el tiempo del último precio.
      if (shown.get(sku) !== price) return;
      this.held.update((held) => new Set([...held].filter((other) => other !== sku)));
    }, HOLD_MS);
  }
}
