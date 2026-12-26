import { Component, computed, inject, linkedSignal, signal } from '@angular/core';
import { takeUntilDestroyed, toObservable } from '@angular/core/rxjs-interop';
import { Router, RouterLink } from '@angular/router';
import {
  ApiError,
  CartItemOut,
  CartStore,
  generalMessage,
  KnownOrders,
  OrdersClient,
  ProductOut,
  Store,
} from '@orderflow/api';
import { Live } from '@orderflow/live';
import { ProductPhoto, StateMessage, Toasts } from '@orderflow/ui';
import { firstValueFrom, interval } from 'rxjs';

@Component({
  selector: 'of-cart-page',
  imports: [ProductPhoto, RouterLink, StateMessage],
  templateUrl: './cart-page.html',
  styleUrl: './cart-page.css',
})
export class CartPage {
  private readonly orders = inject(OrdersClient);
  private readonly known = inject(KnownOrders);
  private readonly router = inject(Router);
  private readonly toasts = inject(Toasts);
  protected readonly store = inject(Store);
  protected readonly cart = inject(CartStore);

  private readonly products = signal<ReadonlyMap<string, ProductOut>>(new Map());
  protected readonly busy = signal(false);
  protected readonly failure = signal<string | null>(null);
  /** Una clave por intento de compra: se conserva mientras no se sepa el resultado. */
  private key = crypto.randomUUID();

  /** Cuándo vence, en el reloj del navegador, que no cambia aunque se ajuste la hora del equipo. */
  private readonly deadline = computed(() => {
    const left = this.cart.cart()?.seconds_left;
    return left == null ? null : performance.now() + left * 1000;
  });
  private readonly now = linkedSignal({
    source: this.deadline,
    computation: () => performance.now(),
  });
  protected readonly minutesLeft = computed(() => {
    const deadline = this.deadline();
    return deadline === null ? null : Math.max(0, Math.ceil((deadline - this.now()) / 60_000));
  });
  protected readonly timeLeft = computed(() => {
    const minutes = this.minutesLeft() ?? 0;
    const hours = Math.floor(minutes / 60);
    return hours > 0 ? `${String(hours)} h ${String(minutes % 60)} min` : `${String(minutes)} min`;
  });
  /** Trazo del anillo: su largo completo es 207. */
  protected readonly ring = computed(() => {
    const total = this.store.tenant()?.policies.cart_ttl_minutes ?? 120;
    return `${String(Math.min(1, (this.minutesLeft() ?? 0) / total) * 207)} 207`;
  });

  constructor() {
    void this.refresh();
    const skus = computed(() => this.cart.cart()?.items.map(({ sku }) => sku) ?? []);
    inject(Live)
      .cart(toObservable(skus))
      .pipe(takeUntilDestroyed())
      .subscribe(() => void this.refresh());
    interval(1000)
      .pipe(takeUntilDestroyed())
      .subscribe(() => {
        this.now.set(performance.now());
      });
  }

  protected stockNote(item: CartItemOut): { text: string; tone: string } {
    const available = this.products().get(item.sku)?.available;
    if (available === undefined) return { text: '', tone: 'neutral' };
    if (available === 0) return { text: 'Sin stock', tone: 'bad' };
    if (available < item.quantity) {
      return { text: `Quedan ${String(available)}; pediste ${String(item.quantity)}`, tone: 'bad' };
    }
    return available <= this.store.lowStock()
      ? { text: `Quedan ${String(available)}`, tone: 'warn' }
      : { text: 'Con stock', tone: 'ok' };
  }

  protected async run(action: Promise<void>): Promise<void> {
    this.failure.set(null);
    this.busy.set(true);
    try {
      await action;
    } finally {
      this.busy.set(false);
    }
  }

  protected async buy(): Promise<void> {
    const cart = this.cart.cart();
    if (cart === null) return;
    try {
      const params = { cart_id: cart.cart_id, 'Idempotency-Key': this.key };
      const order = await firstValueFrom(this.orders.checkout(params));
      this.known.add(order.order_id, this.key);
      this.cart.clear();
      this.toasts.show(
        `Orden creada. Tienes hasta las ${this.store.time(order.pay_until)} para pagar`,
      );
      await this.router.navigate(['/ordenes', order.order_id]);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      const unknown = error.status === 0 || error.status >= 500;
      if (!unknown) this.key = crypto.randomUUID();
      this.failure.set(
        unknown
          ? 'No sabemos si la orden se creó. Vuelve a pulsar Comprar: no se duplicará.'
          : error.code === 'InsufficientStockError'
            ? (error.detail ?? 'No queda stock suficiente')
            : error.code === 'CartPriceChangedError'
              ? 'Algunos precios cambiaron. Revísalos antes de comprar.'
              : generalMessage(error),
      );
      if (!unknown) await this.refresh();
    }
  }

  private async refresh(): Promise<void> {
    const [products] = await Promise.all([
      firstValueFrom(this.orders.listProducts()),
      this.cart.load(),
    ]);
    this.products.set(new Map(products.map((product) => [product.sku, product])));
  }
}
