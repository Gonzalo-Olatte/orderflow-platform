import {
  afterNextRender,
  Component,
  computed,
  DestroyRef,
  DOCUMENT,
  effect,
  ElementRef,
  inject,
  Injector,
  signal,
  untracked,
} from '@angular/core';
import { Router } from '@angular/router';
import {
  ApiError,
  cartMessage,
  CartStore,
  OrderOut,
  Permissions,
  Products,
  Store,
} from '@orderflow/api';
import { BuyButton, createdNotice, StateMessage, Toasts } from '@orderflow/ui';
import { CartData, Line } from './cart-data';
import { CartLine } from './cart-line';

/** Bajo este tiempo se avisa que el carrito está por vencer. */
const EXPIRING_SECONDS = 10 * 60;

/** El carrito: cantidades, avisos de precio y de stock, y la compra (docs/ui-spec.md §5.2). */
@Component({
  selector: 'of-cart-page',
  imports: [BuyButton, CartLine, StateMessage],
  providers: [CartData],
  templateUrl: './cart-page.html',
  styleUrl: './cart-page.css',
})
export class CartPage {
  private readonly router = inject(Router);
  private readonly toasts = inject(Toasts);
  private readonly document = inject(DOCUMENT);
  private readonly injector = inject(Injector);
  private readonly destroyRef = inject(DestroyRef);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly permissions = inject(Permissions);
  protected readonly store = inject(Store);
  protected readonly products = inject(Products);
  protected readonly cart = inject(CartStore);
  protected readonly data = inject(CartData);

  private readonly allowed = this.permissions.can('carts:use_own');
  protected readonly canBuy = this.permissions.can('orders:create_own');

  protected readonly busy = this.cart.changing;
  protected readonly problem = signal<string | null>(null);
  /** Se compró aquí: el carrito sigue a la vista mientras se abre la orden. */
  private readonly justBought = signal(false);
  /** Hay una compra enviada o recién hecha: el carrito no se edita. */
  protected readonly locked = computed(
    () => this.justBought() || this.cart.purchase() !== undefined,
  );

  /** Con una compra en camino, el stock que falta puede ser el de esta misma compra. */
  protected readonly lines = computed(() =>
    this.locked()
      ? this.data.lines().map((line) => ({ ...line, short: false }))
      : this.data.lines(),
  );
  protected readonly pricesToAccept = computed(() =>
    this.lines().some(({ price_change }) => price_change !== null),
  );

  protected readonly view = computed(() => {
    if (!this.allowed) return 'forbidden';
    if (this.cart.expired()) return 'expired';
    if (this.cart.bought() && !this.justBought() && !this.cart.purchase()?.reply) return 'bought';
    if (this.cart.unread()) return this.cart.failure() === null ? 'loading' : 'failed';
    return this.lines().length === 0 ? 'empty' : 'ready';
  });

  /** Cuántas veces lo editó el cliente. */
  private readonly edits = signal(0);
  /** Otro objeto con cada edición, y no al releer: el botón borra el último rechazo cuando cambia. */
  protected readonly purchase = computed(() => {
    this.edits();
    return { cart_id: String(this.cart.id()) };
  });

  protected readonly timeLeft = computed(() => {
    const seconds = this.data.secondsLeft();
    if (!seconds) return 'Venciendo…';
    if (seconds < 60) return 'Tu carrito vence en menos de 1 min';
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    const text =
      hours > 0 ? `${String(hours)} h ${String(minutes % 60)} min` : `${String(minutes)} min`;
    return `Tu carrito vence en ${text}`;
  });
  /** Cambia solo al cruzar los 10 min y el minuto, para no anunciar cada segundo (§9). */
  protected readonly expiring = computed(() => {
    const seconds = this.data.secondsLeft();
    if (seconds === null || seconds > EXPIRING_SECONDS) return null;
    return seconds > 60 ? 'menos de 10 minutos' : 'menos de 1 minuto';
  });

  /** Lo que un lector de pantalla debe saber si la vista cambia sola. */
  protected readonly announcement = computed(() => {
    const view = this.view();
    if (view === 'expired') return 'Tu carrito venció por inactividad';
    return view === 'bought' ? 'Este carrito ya se compró' : '';
  });

  constructor() {
    effect(() => {
      this.view();
      untracked(() => {
        // Se ejecuta antes de dibujar: el control con el foco todavía está.
        if (this.host.nativeElement.contains(this.document.activeElement)) this.keepFocus();
        this.problem.set(null);
      });
    });
  }

  protected setQuantity({ sku }: Line, quantity: number): Promise<void> {
    return this.run(() => this.cart.setQuantity(sku, quantity));
  }

  protected remove({ sku }: Line): Promise<void> {
    return this.run(() => this.cart.remove(sku));
  }

  /** Acepta el precio que muestra el aviso, nunca uno leído al hacer clic. */
  protected accept({ sku, current_price }: Line): Promise<void> {
    if (this.data.holds(sku)) return Promise.resolve();
    return this.run(() => this.cart.acceptPrice(sku, current_price));
  }

  protected renew(): Promise<void> {
    return this.run(() => this.cart.renew());
  }

  protected created(order: OrderOut): void {
    this.justBought.set(true);
    this.toasts.show(createdNotice(order, this.store));
  }

  /** El botón muestra el motivo; aquí se marcan los productos. */
  protected rejected(error: ApiError): void {
    if (error.code === 'CartPriceChangedError') this.cart.markChanges(error);
    if (error.code === 'InsufficientStockError') this.data.refreshStock();
  }

  protected go(...path: string[]): void {
    void this.router.navigate(path);
  }

  private async run(step: () => Promise<void>): Promise<void> {
    if (this.busy() || this.locked()) return;
    this.problem.set(null);
    this.edits.update((edits) => edits + 1);
    try {
      await step();
    } catch (reason) {
      this.explain(reason as ApiError);
    }
    this.keepFocus();
  }

  private explain(error: ApiError): void {
    if (error.code === 'CartPriceChangedError') {
      this.toasts.show('El precio volvió a cambiar. Revísalo antes de aceptarlo');
    } else if (error.code === 'InvalidCartError') {
      this.problem.set('Ese producto ya no está en tu carrito');
    } else {
      this.problem.set(cartMessage(error));
    }
  }

  /** Si el botón pulsado desapareció, el foco pasa al título y no al comienzo de la página. */
  private keepFocus(): void {
    if (this.destroyRef.destroyed) return;
    afterNextRender(
      () => {
        if (this.document.activeElement !== this.document.body) return;
        const title = this.host.nativeElement.querySelector('h1');
        title?.setAttribute('tabindex', '-1');
        title?.focus({ preventScroll: true });
      },
      { injector: this.injector },
    );
  }
}
