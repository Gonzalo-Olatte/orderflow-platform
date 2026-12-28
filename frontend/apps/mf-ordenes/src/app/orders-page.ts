import { Component, computed, inject, input, signal } from '@angular/core';
import { takeUntilDestroyed, toObservable, toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import {
  ApiError,
  generalMessage,
  KnownOrder,
  KnownOrders,
  OrderOut,
  OrdersClient,
  PaymentTransactionOut,
  Permission,
  Permissions,
  REASONS,
  statusView,
  Store,
} from '@orderflow/api';
import { Live } from '@orderflow/live';
import { Badge, Barcode, Dialog, ProductPhoto, StateMessage, Toasts } from '@orderflow/ui';
import { catchError, EMPTY, firstValueFrom, interval, Observable, switchMap } from 'rxjs';

type Action = 'pay' | 'cancel' | 'dispatch' | 'deliver' | 'fail' | 'retract' | 'receive';

interface ActionView {
  readonly id: Action;
  readonly label: string;
  readonly permission: Permission;
}

const ACTIONS: Readonly<Record<Action, ActionView>> = {
  pay: { id: 'pay', label: 'Pagar', permission: 'orders:pay_own' },
  cancel: { id: 'cancel', label: 'Cancelar', permission: 'orders:cancel' },
  dispatch: { id: 'dispatch', label: 'Despachar', permission: 'orders:dispatch' },
  deliver: { id: 'deliver', label: 'Marcar entregada', permission: 'orders:deliver' },
  fail: { id: 'fail', label: 'Entrega fallida', permission: 'orders:fail_delivery' },
  retract: { id: 'retract', label: 'Retracto', permission: 'orders:retract_own' },
  receive: { id: 'receive', label: 'Recibir devolución', permission: 'orders:receive_return' },
};
const BY_STATUS: Readonly<Record<string, readonly Action[]>> = {
  PENDING_PAYMENT: ['pay', 'cancel'],
  AWAITING_DISPATCH: ['dispatch', 'cancel'],
  IN_DISPATCH: ['deliver', 'fail'],
  DELIVERY_FAILED: ['receive'],
  DELIVERED: ['retract'],
  RETURN_PENDING: ['receive'],
};
const TILES = ['PENDING_PAYMENT', 'AWAITING_DISPATCH', 'IN_DISPATCH', 'DELIVERED', 'CANCELLED'];

/** Estados en que la orden ya terminó para el cliente. */
const PAST: ReadonlySet<string> = new Set(['DELIVERED', 'CANCELLED', 'RETURNED']);

interface Row {
  readonly known: KnownOrder;
  readonly order: OrderOut;
}

@Component({
  selector: 'of-orders-page',
  imports: [Badge, Barcode, Dialog, ProductPhoto, RouterLink, StateMessage],
  templateUrl: './orders-page.html',
  styleUrl: './orders-page.css',
})
export class OrdersPage {
  readonly id = input<string>();
  /** `?ver=`: un cliente mira sus órdenes activas o las pasadas. */
  private readonly params = toSignal(inject(ActivatedRoute).queryParamMap);
  protected readonly past = computed(() => this.params()?.get('ver') === 'pasadas');
  protected readonly isStore = computed(() => this.permissions.can('orders:read'));

  private readonly client = inject(OrdersClient);
  private readonly known = inject(KnownOrders);
  protected readonly permissions = inject(Permissions);
  private readonly router = inject(Router);
  private readonly toasts = inject(Toasts);
  protected readonly store = inject(Store);
  protected readonly statusView = statusView;
  protected readonly steps = ['Pendiente de pago', 'Pagada', 'En despacho', 'Entregada'];

  private readonly rows = signal<readonly Row[] | null>(null);
  private readonly names = signal<ReadonlyMap<string, string>>(new Map());
  protected readonly failure = signal<string | null>(null);
  protected readonly status = signal<string | null>(null);
  protected readonly loaded = computed(() => this.rows() !== null);

  protected readonly tiles = computed(() =>
    TILES.map((status) => {
      const all = this.rows() ?? [];
      const count = all.filter(({ order }) => order.status === status).length;
      return { status, count, ...statusView({ status } as OrderOut) };
    }),
  );
  protected readonly shown = computed(() =>
    (this.rows() ?? []).filter(
      ({ order }) =>
        (this.isStore() || PAST.has(order.status) === this.past()) &&
        (this.status() === null || order.status === this.status()),
    ),
  );
  protected readonly tabs = computed(() => {
    const past = (this.rows() ?? []).filter(({ order }) => PAST.has(order.status)).length;
    return [
      {
        ver: 'activas',
        label: 'Activas',
        count: (this.rows()?.length ?? 0) - past,
        on: !this.past(),
      },
      { ver: 'pasadas', label: 'Pasadas', count: past, on: this.past() },
    ];
  });
  protected readonly selected = computed(() => {
    const id = this.id();
    return id === undefined
      ? this.shown()[0]
      : this.rows()?.find(({ order }) => order.order_id === id);
  });
  protected readonly actions = computed(() =>
    (BY_STATUS[this.selected()?.order.status ?? ''] ?? [])
      .map((action) => ACTIONS[action])
      .filter(
        ({ id, permission }) =>
          this.permissions.can(permission) ||
          (id === 'cancel' && this.permissions.can('orders:cancel_own')),
      ),
  );

  protected readonly action = signal<ActionView | null>(null);
  protected readonly transaction = signal<PaymentTransactionOut | null>(null);
  protected readonly busy = signal(false);
  protected readonly actionError = signal<string | null>(null);

  constructor() {
    void this.load();
    const live = inject(Live);
    const selectedId = computed(() => this.selected()?.order.order_id);
    toObservable(selectedId)
      .pipe(
        switchMap((id) => (id === undefined ? EMPTY : live.order(id))),
        takeUntilDestroyed(),
      )
      .subscribe(() => void this.refresh());
    // Una orden impaga vence sola: mientras no exista la lista de la API, se relee cada 30 s.
    interval(30_000)
      .pipe(takeUntilDestroyed())
      .subscribe(() => void this.refresh());
  }

  protected name(sku: string): string {
    return this.names().get(sku) ?? sku;
  }

  private units(order: OrderOut): number {
    return order.lines.reduce((sum, line) => sum + line.quantity, 0);
  }

  protected title(order: OrderOut): string {
    const [first, ...rest] = order.lines;
    const name = first ? this.name(first.sku) : '';
    return rest.length === 0 ? name : `${name} y ${String(rest.length)} más`;
  }

  /** Plazo, seguimiento o motivo, según el estado. */
  protected note(order: OrderOut): string {
    switch (order.status) {
      case 'PENDING_PAYMENT':
        return `Pagar antes de las ${this.store.time(order.pay_until)}`;
      case 'AWAITING_DISPATCH':
        return 'Lista para preparar';
      case 'IN_DISPATCH':
        return `${order.courier ?? ''} ${order.tracking_number ?? ''}`;
      case 'DELIVERED':
        return `Retracto hasta el ${this.lastRetractDay(order)}`;
      default:
        return REASONS[order.cancel_reason ?? order.delivery_failure_reason ?? ''] ?? '';
    }
  }

  protected async load(): Promise<void> {
    this.failure.set(null);
    try {
      const [known, products] = await Promise.all([
        this.known.load(),
        firstValueFrom(this.client.listProducts()),
      ]);
      this.names.set(new Map(products.map(({ sku, name }) => [sku, name])));
      const wanted = [...known];
      const id = this.id();
      if (id !== undefined && !wanted.some((order) => order.id === id)) {
        wanted.unshift({ id, key: '', createdAt: '' });
      }
      const rows = await Promise.all(
        wanted.map(async (order) => ({ known: order, order: await this.read(order.id) })),
      );
      this.rows.set(rows.filter((row): row is Row => row.order !== null));
    } catch (error) {
      this.failure.set(message(error));
    }
  }

  protected open(action: ActionView): void {
    this.actionError.set(null);
    this.transaction.set(null);
    this.action.set(action);
    if (action.id === 'pay') void this.attempt(() => this.startPayment());
  }

  protected answer(approve: boolean): Promise<void> {
    return this.attempt(async (order_id) => {
      const token = this.transaction()?.token;
      if (token === undefined) return;
      await firstValueFrom(this.client.answerPayment({ body: { token, approve } }));
      const payment = await firstValueFrom(
        this.client.confirmPayment({ order_id, body: { token } }),
      );
      this.done(payment.result === 'ACCEPTED' ? 'Pago aprobado' : 'Pago rechazado');
    });
  }

  protected confirm(first = '', second = ''): Promise<void> {
    const requests: Partial<Record<Action, (order_id: string) => Observable<OrderOut>>> = {
      cancel: (order_id) => this.client.cancelOrder({ order_id, body: { reason: first } }),
      dispatch: (order_id) =>
        this.client.dispatchOrder({ order_id, body: { courier: first, tracking_number: second } }),
      deliver: (order_id) => this.client.deliverOrder({ order_id }),
      fail: (order_id) => this.client.failDelivery({ order_id, body: { reason: first } }),
      retract: (order_id) => this.client.retractOrder({ order_id }),
      receive: (order_id) => this.client.receiveReturn({ order_id }),
    };
    return this.attempt(async (id) => {
      const action = this.action();
      const request = action && requests[action.id];
      if (!request) return;
      const order = await firstValueFrom(request(id));
      const units = this.units(order);
      this.done(
        action.id === 'cancel'
          ? `Orden cancelada. Volvieron al stock: ${String(units)}`
          : statusView(order).label,
      );
    });
  }

  protected async copy(text: string): Promise<void> {
    await navigator.clipboard.writeText(text);
    this.toasts.show('Copiado');
  }

  private async startPayment(): Promise<void> {
    const order_id = this.selected()?.order.order_id;
    if (order_id === undefined) return;
    this.transaction.set(await firstValueFrom(this.client.startPayment({ order_id })));
  }

  private done(text: string): void {
    this.action.set(null);
    this.toasts.show(text);
  }

  private async attempt(step: (orderId: string) => Promise<void>): Promise<void> {
    const id = this.selected()?.order.order_id;
    if (id === undefined) return;
    // La dirección pasa a la de esta orden: al cambiar de estado podría salir del filtro.
    await this.router.navigate(['/ordenes', id]);
    this.busy.set(true);
    this.actionError.set(null);
    try {
      await step(id);
    } catch (error) {
      this.actionError.set(
        error instanceof ApiError && error.code === 'InvalidOrderTransitionError'
          ? 'La orden cambió mientras la veías'
          : message(error),
      );
    } finally {
      this.busy.set(false);
      await this.refresh();
    }
  }

  private async refresh(): Promise<void> {
    const rows = this.rows();
    if (rows === null) return;
    const fresh = await Promise.all(
      rows.map(async (row) => ({
        ...row,
        order: (await this.read(row.order.order_id)) ?? row.order,
      })),
    );
    this.rows.set(fresh);
  }

  private read(order_id: string): Promise<OrderOut | null> {
    return firstValueFrom(this.client.getOrder({ order_id }).pipe(catchError(() => [null])));
  }

  private lastRetractDay(order: OrderOut): string {
    const end = new Date(order.retract_until ?? '').getTime() - 1;
    return this.store.date(new Date(end).toISOString());
  }
}

function message(error: unknown): string {
  if (error instanceof ApiError) return generalMessage(error);
  throw error;
}
