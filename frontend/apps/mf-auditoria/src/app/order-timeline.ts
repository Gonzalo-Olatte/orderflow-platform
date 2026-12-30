import {
  Component,
  computed,
  DestroyRef,
  ElementRef,
  inject,
  input,
  OnInit,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterLink } from '@angular/router';
import {
  ApiError,
  AuditClient,
  generalMessage,
  OrderOut,
  OrdersClient,
  Permissions,
  Products,
  Store,
  TimelineEvent,
} from '@orderflow/api';
import { Live } from '@orderflow/live';
import { Badge, Icon, ProductPhoto, StateMessage, statusView } from '@orderflow/ui';
import { catchError, EMPTY, filter, interval, merge, Subject, switchMap } from 'rxjs';
import { elapsed, eventView } from './order-event';

/** Cada cuánto se relee una orden con un pago en curso: si el pago no se cobra, ningún evento lo avisa. */
const POLL_MS = 5_000;

/**
 * Los eventos de una orden, desde audit-catalog. orders-inventory solo aporta los nombres de los productos y
 * el resumen: si no responde, la línea de tiempo se ve igual. Cada orden lleva su propio componente: no se
 * cambia `orderId`.
 */
@Component({
  selector: 'of-order-timeline',
  host: { tabindex: '-1' },
  imports: [Badge, Icon, ProductPhoto, RouterLink, StateMessage],
  templateUrl: './order-timeline.html',
  styleUrl: './order-timeline.css',
})
export class OrderTimeline implements OnInit {
  private readonly audit = inject(AuditClient);
  private readonly orders = inject(OrdersClient);
  private readonly live = inject(Live);
  private readonly permissions = inject(Permissions);
  private readonly destroyed = inject(DestroyRef);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly reads = new Subject<void>();
  private readonly follows = new Subject<void>();
  protected readonly products = inject(Products);
  protected readonly store = inject(Store);

  readonly orderId = input.required<string>();

  private readonly timeline = signal<readonly TimelineEvent[] | null>(null);
  private readonly error = signal<ApiError | null>(null);
  /** Los que llegaron con la vista abierta, en la última lectura que trajo alguno. */
  private readonly arrived = signal<readonly TimelineEvent[]>([]);
  protected readonly order = signal<OrderOut | null>(null);
  /** Los eventos nuevos no llegan solos. */
  protected readonly liveStopped = signal(false);

  protected readonly view = statusView;
  protected readonly seesOrder =
    this.permissions.can('orders:read') || this.permissions.can('orders:read_own');
  protected readonly number = computed(() => this.orderId().slice(0, 8));
  protected readonly heading = computed(() => `Auditoría de la orden ${this.number()}`);
  /** La auditoría no distingue una orden que no existe de una cuyos eventos no han llegado. */
  protected readonly missing = computed(() => this.error()?.status === 404);
  protected readonly failure = computed(() => {
    const error = this.error();
    if (error === null) return null;
    if (error.status === 404)
      return 'Aún no hay eventos de esta orden. Si la acabas de crear, aparecerán en unos segundos.';
    return error.status === 503
      ? 'La auditoría no está disponible en este momento.'
      : generalMessage(error);
  });
  protected readonly image = computed(() => {
    const images = this.store.brand()?.images;
    return this.missing()
      ? (images?.empty_timeline ?? '/assets/brand/empty-timeline.svg')
      : (images?.error ?? '/assets/brand/error.svg');
  });
  protected readonly events = computed(
    () =>
      this.timeline()?.map((event, index, all) => {
        const previous = all[index - 1];
        return {
          ...eventView(event, this.store, this.products),
          event,
          after: previous ? elapsed(previous, event) : '',
          json: JSON.stringify(event, null, 2),
          arrived: this.arrived().some(({ event_id }) => event_id === event.event_id),
        };
      }) ?? null,
  );
  protected readonly total = computed(() => {
    const [first, ...others] = this.timeline() ?? [];
    const last = others.at(-1);
    return first && last ? elapsed(first, last) : '';
  });
  protected readonly announcement = computed(() =>
    this.arrived()
      .map((event) => `Nuevo evento: ${eventView(event, this.store, this.products).label}`)
      .join('. '),
  );

  ngOnInit(): void {
    const order_id = this.orderId();
    // Una lectura nueva reemplaza a la que esté en curso: nunca queda la anterior.
    this.reads
      .pipe(
        switchMap(() =>
          this.audit.orderTimeline({ order_id }).pipe(
            catchError((error: ApiError) => {
              this.error.set(error);
              return EMPTY;
            }),
          ),
        ),
        takeUntilDestroyed(this.destroyed),
      )
      .subscribe(({ events }) => {
        this.show(events);
      });
    if (this.seesOrder) {
      const paying = interval(POLL_MS).pipe(
        filter(() => this.order()?.payment_in_progress === true),
      );
      merge(this.reads, paying)
        .pipe(
          switchMap(() => this.orders.getOrder({ order_id }).pipe(catchError(() => EMPTY))),
          takeUntilDestroyed(this.destroyed),
        )
        .subscribe((order) => {
          this.order.set(order);
        });
    }
    // Lo que llega en vivo ya está en la línea de tiempo: se vuelve a leer, completa y en orden.
    this.follows
      .pipe(
        switchMap(() => this.live.order(order_id)),
        takeUntilDestroyed(this.destroyed),
      )
      .subscribe((update) => {
        const stopped = update.type === 'unavailable';
        this.liveStopped.set(stopped);
        if (!stopped) this.reads.next();
      });
    this.start();
  }

  /** "Reintentar". El botón desaparece al pulsarlo: el foco queda en la vista y no vuelve al inicio. */
  protected retry(): void {
    this.host.nativeElement.focus({ preventScroll: true });
    this.start();
  }

  /** Lee la línea de tiempo y sigue sus cambios. */
  private start(): void {
    this.error.set(null);
    this.liveStopped.set(false);
    this.products.load();
    this.reads.next();
    this.follows.next();
  }

  private show(events: readonly TimelineEvent[]): void {
    const before = this.timeline() ?? (this.missing() ? [] : null);
    if (before !== null) {
      const known = new Set(before.map(({ event_id }) => event_id));
      const arrived = events.filter(({ event_id }) => !known.has(event_id));
      if (arrived.length > 0) this.arrived.set(arrived);
    }
    this.timeline.set(events);
    this.error.set(null);
  }
}
