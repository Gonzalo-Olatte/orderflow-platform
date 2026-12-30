import {
  afterNextRender,
  Component,
  computed,
  effect,
  ElementRef,
  inject,
  Injector,
  input,
  linkedSignal,
  OnInit,
} from '@angular/core';
import { RouterLink } from '@angular/router';
import { OrderOut, Permissions, Purchases, Store } from '@orderflow/api';
import { Barcode, ProductPhoto, Toasts } from '@orderflow/ui';
import { OrderData } from './order-data';
import { OrderDialog } from './order-dialog';
import {
  Action,
  ACTIONS,
  actionsFor,
  noteOf,
  remaining,
  shortNumber,
  statusView,
  STEPS,
} from './order-view';
import { PaymentDialog } from './payment-dialog';
import { Products } from './products';

/** Lo que falta para pagar se anuncia solo al cruzar estos segundos, no cada uno. */
const ANNOUNCED = [
  { from: 60, text: 'Queda menos de un minuto para pagar' },
  { from: 600, text: 'Quedan menos de 10 minutos para pagar' },
];

/** Una orden con sus acciones. Cada orden lleva su propio componente: no se cambia `orderId`. */
@Component({
  selector: 'of-order-detail',
  imports: [Barcode, OrderDialog, PaymentDialog, ProductPhoto, RouterLink],
  providers: [OrderData],
  templateUrl: './order-detail.html',
  styleUrl: './order-detail.css',
})
export class OrderDetail implements OnInit {
  protected readonly data = inject(OrderData);
  protected readonly store = inject(Store);
  protected readonly products = inject(Products);
  protected readonly permissions = inject(Permissions);
  protected readonly purchases = inject(Purchases);
  private readonly toasts = inject(Toasts);
  private readonly injector = inject(Injector);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);

  readonly orderId = input.required<string>();
  /** La misma orden como está en la lista, para mostrarla mientras llega la actual. */
  readonly known = input<OrderOut>();
  /** Si se eligió, y no es solo la primera de la lista. */
  readonly chosen = input(false);

  protected readonly steps = STEPS;
  protected readonly labels = ACTIONS;
  protected readonly view = statusView;
  protected readonly number = shortNumber;
  protected readonly note = noteOf;
  protected readonly remaining = remaining;

  protected readonly actions = computed<readonly Action[]>(() => {
    const order = this.data.order();
    return order ? actionsFor(order, this.data.secondsLeft(), this.permissions) : [];
  });
  /**
   * El diálogo abierto. Se cierra solo si la orden cambió y la acción ya no corresponde, salvo mientras se
   * envía. El de pago espera el resultado aunque el pago ya figure en curso.
   */
  protected readonly dialog = linkedSignal<
    { valid: readonly Action[]; busy: boolean },
    Action | null
  >({
    source: () => ({ valid: this.validDialogs(), busy: this.data.busy() }),
    computation: ({ valid, busy }, previous) => {
      const open = previous?.value ?? null;
      return open !== null && (busy || valid.includes(open)) ? open : null;
    },
  });
  private readonly validDialogs = computed<readonly Action[]>(() =>
    this.data.order()?.status === 'PENDING_PAYMENT' ? [...this.actions(), 'pay'] : this.actions(),
  );
  protected readonly announcement = computed(() => {
    const left = this.data.secondsLeft() ?? Infinity;
    return ANNOUNCED.find(({ from }) => left <= from)?.text ?? '';
  });

  constructor() {
    let wasOpen = false;
    effect(() => {
      const open = this.dialog() !== null;
      if (wasOpen && !open) this.keepFocus();
      wasOpen = open;
    });
    effect(() => {
      if (this.chosen()) this.approach();
    });
  }

  ngOnInit(): void {
    this.data.start(this.orderId(), this.known());
  }

  /** De a una: con otra acción en camino, sus resultados se cruzarían. */
  protected start(action: Action): void {
    if (!this.data.busy()) this.dialog.set(action);
  }

  protected async copy(text: string, what: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(text);
      this.toasts.show(`${what} copiado`);
    } catch {
      // El navegador solo permite copiar en HTTPS o localhost, y con permiso.
      this.toasts.show('Tu navegador no permite copiar. Selecciona el texto');
    }
  }

  /** En una ventana angosta el detalle queda sobre la lista: si su título no se ve, se acerca. */
  private approach(): void {
    afterNextRender(
      () => {
        const host = this.host.nativeElement;
        (host.querySelector('h2') ?? host).scrollIntoView({ block: 'nearest' });
      },
      { injector: this.injector },
    );
  }

  /** El botón que abrió el diálogo puede ya no estar: el foco pasa al número de la orden. */
  private keepFocus(): void {
    afterNextRender(
      () => {
        const host = this.host.nativeElement;
        const { activeElement, body } = host.ownerDocument;
        if (activeElement === body) host.querySelector<HTMLElement>('#order-number')?.focus();
      },
      { injector: this.injector },
    );
  }
}
