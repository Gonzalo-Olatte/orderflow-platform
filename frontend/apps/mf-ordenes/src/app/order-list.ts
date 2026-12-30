import { computed, inject, Injectable, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import {
  ApiError,
  generalMessage,
  OrderOut,
  OrderPageOut,
  OrdersClient,
  OrderStatus,
} from '@orderflow/api';
import { catchError, EMPTY, Subject, switchMap } from 'rxjs';

/** Una página de la lista, con sus filtros. */
interface Query {
  readonly statuses: readonly OrderStatus[];
  /** Los `after` usados para llegar a esta página: ninguno en la primera. Sirven para volver atrás. */
  readonly path: readonly string[];
}

/** La lista de órdenes, por páginas. */
@Injectable()
export class OrderList {
  private readonly client = inject(OrdersClient);
  private readonly reads = new Subject<Query>();
  private query: Query = { statuses: [], path: [] };
  /** La lectura que está a la vista. */
  private shown: Query | null = null;
  /** Lo que cambió durante la lectura en curso, que pudo empezar antes del cambio. */
  private readonly changed = new Map<string, OrderOut>();

  private readonly page = signal<OrderPageOut | null>(null);
  private readonly currentPath = signal<readonly string[]>([]);
  private readonly currentFailure = signal<string | null>(null);
  private readonly reading = signal(true);
  private readonly firstOrder = signal<string | null>(null);

  /** `null` hasta la primera lectura. */
  readonly orders = computed(() => this.page()?.orders ?? null);
  readonly pageNumber = computed(() => this.currentPath().length + 1);
  readonly hasNext = computed(() => (this.page()?.next_after ?? null) !== null);
  readonly failure = this.currentFailure.asReadonly();
  readonly loading = this.reading.asReadonly();
  /** Pasar de página parte de la que está a la vista: hay que esperar a que sea la pedida. */
  readonly settled = computed(() => !this.loading() && this.failure() === null);
  /** La orden que se muestra si no se eligió otra: la primera, y la misma al volver a leer la página. */
  readonly first = this.firstOrder.asReadonly();

  constructor() {
    // Una lectura nueva reemplaza a la que esté en curso: nunca queda la página anterior.
    this.reads
      .pipe(
        switchMap((query) =>
          this.client
            .listOrders({
              status: query.statuses.length === 0 ? undefined : [...query.statuses],
              after: query.path.at(-1),
            })
            .pipe(
              catchError((error: ApiError) => {
                this.reading.set(false);
                this.currentFailure.set(generalMessage(error));
                return EMPTY;
              }),
            ),
        ),
        takeUntilDestroyed(),
      )
      .subscribe((page) => {
        this.reading.set(false);
        const orders = page.orders.map((order) => this.changed.get(order.order_id) ?? order);
        this.page.set({ ...page, orders });
        this.currentPath.set(this.query.path);
        const again = this.shown === this.query;
        this.shown = this.query;
        this.firstOrder.update((current) =>
          again && orders.some(({ order_id }) => order_id === current)
            ? current
            : (orders[0]?.order_id ?? null),
        );
      });
  }

  /** Muestra la primera página con esos estados; sin ninguno, todas las órdenes. */
  filter(statuses: readonly OrderStatus[]): void {
    this.read({ statuses, path: [] });
  }

  next(): void {
    const after = this.page()?.next_after;
    if (after && this.settled()) this.read({ ...this.query, path: [...this.currentPath(), after] });
  }

  previous(): void {
    if (this.pageNumber() > 1 && this.settled())
      this.read({ ...this.query, path: this.currentPath().slice(0, -1) });
  }

  /** Vuelve a leer la misma página, o la que no se pudo leer. */
  reload(): void {
    this.read(this.query);
  }

  /** Pone al día una orden que cambió. Sigue en la lista aunque ya no pase el filtro, hasta releerla. */
  update(order: OrderOut): void {
    this.changed.set(order.order_id, order);
    this.page.update(
      (page) =>
        page && {
          ...page,
          orders: page.orders.map((other) => (other.order_id === order.order_id ? order : other)),
        },
    );
  }

  private read(query: Query): void {
    this.query = query;
    this.changed.clear();
    this.reading.set(true);
    this.currentFailure.set(null);
    this.reads.next(query);
  }
}
