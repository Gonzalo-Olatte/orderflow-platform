import {
  afterNextRender,
  Component,
  computed,
  ElementRef,
  inject,
  Injector,
  signal,
} from '@angular/core';
import { RouterLink } from '@angular/router';
import {
  ApiError,
  hasWords,
  OrderIn,
  OrderOut,
  Permissions,
  ProductOut,
  Purchases,
  Store,
} from '@orderflow/api';
import { BuyButton, ProductPhoto, Toasts } from '@orderflow/ui';
import { deadline, STATUSES, statusView } from './order-view';
import { Products } from './products';

/** Cuántos productos muestra el buscador a la vez. */
const RESULTS = 6;
/** El tope de la plataforma, hasta conocer el de la tienda. */
const MAX_LINES = 150;

interface Line {
  readonly sku: string;
  /** `null` mientras lo escrito no sea una cantidad. */
  readonly quantity: number | null;
}

/** Arma una orden sin pasar por el carrito (docs/ui-spec.md §5.4). */
@Component({
  selector: 'of-new-order-page',
  imports: [BuyButton, ProductPhoto, RouterLink],
  templateUrl: './new-order-page.html',
  styleUrl: './new-order-page.css',
})
export class NewOrderPage {
  private readonly purchases = inject(Purchases);
  private readonly toasts = inject(Toasts);
  private readonly injector = inject(Injector);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  protected readonly store = inject(Store);
  protected readonly products = inject(Products);
  protected readonly allowed = inject(Permissions).can('orders:create_own');

  protected readonly query = signal('');
  private readonly items = signal<readonly Line[]>([]);
  /** Se envió y no se conoce el resultado: las líneas no se editan. */
  protected readonly locked = computed(() => this.purchases.open({ items: [] }) !== undefined);

  protected readonly lines = computed(() =>
    this.items().map(({ sku, quantity }) => {
      const product = this.products.all()?.get(sku);
      const available = product?.available ?? null;
      return {
        sku,
        quantity,
        product,
        available,
        short: available !== null && (quantity ?? 0) > available,
        subtotal: Number(product?.price ?? 0) * (quantity ?? 0),
      };
    }),
  );
  protected readonly total = computed(() =>
    this.lines().reduce((sum, { subtotal }) => sum + subtotal, 0),
  );
  protected readonly currency = computed(() => this.lines()[0]?.product?.currency);
  protected readonly maxLines = computed(
    () => this.store.tenant()?.effective_max_order_lines ?? MAX_LINES,
  );
  protected readonly full = computed(() => this.items().length >= this.maxLines());

  private readonly found = computed(() => {
    const added = new Set(this.items().map(({ sku }) => sku));
    return [...(this.products.all()?.values() ?? [])].filter(
      ({ sku, name }) => !added.has(sku) && hasWords(`${name} ${sku}`, this.query()),
    );
  });
  protected readonly results = computed(() => this.found().slice(0, RESULTS));
  protected readonly hidden = computed(() => this.found().length - this.results().length);

  /** Solo cambia con las líneas: así un rechazo sigue a la vista hasta que se corrige la orden. */
  protected readonly purchase = computed<OrderIn>(() => ({
    items: this.items().map(({ sku, quantity }) => ({ sku, quantity: quantity ?? 0 })),
  }));
  protected readonly incomplete = computed(
    () => this.items().length === 0 || this.items().some(({ quantity }) => quantity === null),
  );

  constructor() {
    this.products.load();
    const sent = this.purchases.open({ items: [] })?.request as OrderIn | undefined;
    if (sent) this.items.set(sent.items);
  }

  protected add({ sku }: ProductOut): void {
    if (this.full() || this.locked()) return;
    this.items.update((lines) => [...lines, { sku, quantity: 1 }]);
    this.focus(quantityId(sku));
  }

  protected change(sku: string, quantity: number): void {
    const valid = Number.isInteger(quantity) && quantity > 0;
    this.items.update((lines) =>
      lines.map((line) => (line.sku === sku ? { sku, quantity: valid ? quantity : null } : line)),
    );
  }

  protected use(sku: string, available: number): void {
    this.change(sku, available);
    this.focus(quantityId(sku));
  }

  protected remove(sku: string): void {
    this.items.update((lines) => lines.filter((line) => line.sku !== sku));
    this.focus('product-search');
  }

  /** Al reintentar mucho después, la orden ya creada puede estar pagada o cancelada. */
  protected created(order: OrderOut): void {
    const view = statusView(order);
    this.toasts.show(
      view === STATUSES.PENDING_PAYMENT
        ? `Orden creada. Págala antes ${deadline(order.pay_until, this.store)}`
        : `La orden ya estaba creada: ${view.label}`,
    );
  }

  /** Sin stock suficiente se vuelve a leer, para marcar qué líneas no alcanzan. */
  protected rejected(error: ApiError): void {
    if (error.code === 'InsufficientStockError')
      void this.products.refresh(this.items().map(({ sku }) => sku));
  }

  protected readonly quantityId = quantityId;

  /** El botón pulsado desaparece: el foco pasa a donde sigue el trabajo. */
  private focus(id: string): void {
    afterNextRender(
      () => {
        this.host.nativeElement.querySelector<HTMLElement>(`[id="${id}"]`)?.focus();
      },
      { injector: this.injector },
    );
  }
}

function quantityId(sku: string): string {
  return `quantity-${sku}`;
}
