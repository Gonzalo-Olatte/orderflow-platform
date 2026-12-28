import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { takeUntilDestroyed, toObservable } from '@angular/core/rxjs-interop';
import { Router, RouterLink } from '@angular/router';
import {
  ApiError,
  AuditClient,
  generalMessage,
  KnownOrders,
  OrderOut,
  OrdersClient,
  REASONS,
  statusView,
  Store,
  TimelineEvent,
} from '@orderflow/api';
import { Live } from '@orderflow/live';
import {
  Badge,
  Icon,
  IconName,
  Look,
  ProductPhoto,
  StateMessage,
  Tone,
  Units,
  UnitState,
} from '@orderflow/ui';
import { catchError, EMPTY, firstValueFrom, switchMap } from 'rxjs';

const EVENTS: Readonly<Record<string, readonly [label: string, icon: IconName, tone: Tone]>> = {
  OrderCreated: ['Orden creada', 'orders', 'warn'],
  OrderPaid: ['Pago aprobado', 'card', 'info'],
  OrderDispatched: ['Despachada', 'truck', 'info'],
  OrderDelivered: ['Entregada', 'check', 'ok'],
  OrderRetracted: ['Retracto aceptado', 'back', 'info'],
  OrderDeliveryFailed: ['No se pudo entregar', 'alert', 'bad'],
  OrderReturned: ['Devolución recibida', 'back', 'neutral'],
  OrderCancelled: ['Cancelada', 'cross', 'bad'],
  RefundRequested: ['Reembolso solicitado', 'card', 'warn'],
};

/** Qué pasa con las unidades de la orden en cada evento: siguen apartadas, salen o vuelven. */
const FATES: Readonly<Record<string, UnitState>> = {
  OrderCreated: 'held',
  OrderPaid: 'held',
  OrderCancelled: 'free',
  OrderReturned: 'free',
};

@Component({
  selector: 'of-timeline-page',
  imports: [Badge, Icon, ProductPhoto, RouterLink, StateMessage, Units],
  templateUrl: './timeline-page.html',
  styleUrl: './timeline-page.css',
})
export class TimelinePage {
  /** Número de orden de `/ordenes/:id/auditoria`. En `/auditoria` no hay orden elegida. */
  readonly id = input<string>();

  private readonly audit = inject(AuditClient);
  private readonly orders = inject(OrdersClient);
  private readonly known = inject(KnownOrders);
  private readonly router = inject(Router);
  protected readonly look = inject(Look);
  protected readonly store = inject(Store);

  private readonly names = signal<ReadonlyMap<string, string>>(new Map());
  private readonly timeline = signal<readonly TimelineEvent[] | null>(null);
  protected readonly order = signal<OrderOut | null>(null);
  protected readonly recent = signal<readonly OrderOut[] | null>(null);
  protected readonly failure = signal<string | null>(null);
  protected readonly open = signal<string | null>(null);
  protected readonly status = computed(() => {
    const order = this.order();
    return order && statusView(order);
  });
  protected readonly units = computed(() =>
    (this.order()?.lines ?? []).reduce((sum, line) => sum + line.quantity, 0),
  );
  protected readonly events = computed(
    () =>
      this.timeline()?.map((event, index, all) => {
        const [label, icon, tone] = EVENTS[event.event_type] ?? [
          event.event_type,
          'clock' as const,
          'neutral' as const,
        ];
        const next = all[index + 1];
        return {
          ...event,
          label,
          icon,
          tone,
          fate: FATES[event.event_type] ?? 'gone',
          detail: this.sentence(event),
          gap: next && `${elapsed(event.occurred_at, next.occurred_at)} después`,
          json: JSON.stringify(event, null, 2),
        };
      }) ?? null,
  );
  protected readonly total = computed(() => {
    const events = this.timeline() ?? [];
    const first = events[0];
    const last = events.at(-1);
    return first && last && first !== last ? elapsed(first.occurred_at, last.occurred_at) : null;
  });

  constructor() {
    const live = inject(Live);
    void this.loadNames();
    effect(() => {
      const id = this.id();
      this.timeline.set(null);
      this.order.set(null);
      this.failure.set(null);
      if (id === undefined) void this.loadRecent();
      else void this.load();
    });
    toObservable(this.id)
      .pipe(
        switchMap((id) => (id === undefined ? EMPTY : live.order(id))),
        takeUntilDestroyed(),
      )
      .subscribe(() => void this.load());
  }

  protected name(sku: string): string {
    return this.names().get(sku) ?? sku;
  }

  protected statusOf(order: OrderOut) {
    return statusView(order);
  }

  protected title(order: OrderOut): string {
    return order.lines.map(({ sku }) => this.name(sku)).join(', ');
  }

  protected search(text: string): void {
    const id = text.trim();
    if (id) void this.router.navigate(['/ordenes', id, 'auditoria']);
  }

  protected async load(): Promise<void> {
    const order_id = this.id();
    if (order_id === undefined) return;
    try {
      const [timeline, order] = await Promise.all([
        firstValueFrom(this.audit.orderTimeline({ order_id })),
        firstValueFrom(this.orders.getOrder({ order_id }).pipe(catchError(() => [null]))),
      ]);
      if (order_id !== this.id()) return;
      this.timeline.set(timeline.events);
      this.order.set(order);
      this.failure.set(null);
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      if (this.timeline() !== null) return;
      this.failure.set(
        error.status === 404
          ? 'Aún no hay eventos de esta orden. Si la acabas de crear, aparecerán en unos segundos.'
          : error.status === 503 || error.status === 0
            ? 'La auditoría no está disponible en este momento.'
            : generalMessage(error),
      );
    }
  }

  private async loadNames(): Promise<void> {
    const products = await firstValueFrom(this.orders.listProducts());
    this.names.set(new Map(products.map(({ sku, name }) => [sku, name])));
  }

  private async loadRecent(): Promise<void> {
    const known = await this.known.load();
    const orders = await Promise.all(
      known
        .slice(0, 8)
        .map(({ id }) =>
          firstValueFrom(this.orders.getOrder({ order_id: id }).pipe(catchError(() => [null]))),
        ),
    );
    this.recent.set(orders.filter((order) => order !== null));
  }

  /** La frase para el operador; el evento técnico queda debajo. */
  private sentence({ event_type, payload }: TimelineEvent): string {
    const text = (field: string) => String(payload[field] ?? '');
    const units = (field: string) =>
      ((payload[field] ?? []) as { sku: string; quantity: number }[])
        .map(({ sku, quantity }) => `${String(quantity)} ${this.name(sku)}`)
        .join(', ');
    switch (event_type) {
      case 'OrderCreated':
        return `${units('lines')} por ${this.store.money(text('total'))}. Quedaron reservados.`;
      case 'OrderPaid':
        return `La pasarela confirmó ${this.store.money(text('total'))}.`;
      case 'OrderDispatched':
        return `Salió de la bodega con ${text('courier')}, seguimiento ${text('tracking_number')}.`;
      case 'OrderDelivered':
        return 'Empezó el plazo de retracto.';
      case 'OrderCancelled':
        return `${REASONS[text('reason')] ?? text('reason')}. Volvieron al stock: ${units('released')}.`;
      case 'OrderReturned':
        return `Volvieron al stock: ${units('returned')}.`;
      case 'OrderDeliveryFailed':
        return `${REASONS[text('reason')] ?? text('reason')}.`;
      case 'RefundRequested':
        return `Hay que devolver ${this.store.money(text('amount'))}.`;
      default:
        return '';
    }
  }
}

function elapsed(from: string, to: string): string {
  const seconds = Math.round((Date.parse(to) - Date.parse(from)) / 1000);
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  const days = Math.floor(hours / 24);
  if (days > 0) return `${String(days)} d ${String(hours % 24)} h`;
  if (hours > 0) return `${String(hours)} h ${String(minutes % 60)} min`;
  return minutes > 0 ? `${String(minutes)} min` : `${String(seconds)} s`;
}
