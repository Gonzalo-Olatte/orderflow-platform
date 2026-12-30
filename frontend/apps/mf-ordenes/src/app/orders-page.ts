import { Component, computed, effect, inject, input, untracked } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import {
  ACTIVE_ORDERS,
  OrderOut,
  OrderStatus,
  PAST_ORDERS,
  Permissions,
  Store,
} from '@orderflow/api';
import { Badge, Icon, ProductPhoto, StateMessage } from '@orderflow/ui';
import { OrderDetail } from './order-detail';
import { OrderList } from './order-list';
import { noteOf, shortNumber, STATUSES, statusView } from './order-view';
import { Products } from './products';

const ALL_STATUSES = Object.keys(STATUSES) as OrderStatus[];

/** La lista de órdenes y, a su lado, la elegida. Los filtros están en la dirección: `?estado=`, repetible. */
@Component({
  selector: 'of-orders-page',
  imports: [Badge, Icon, OrderDetail, ProductPhoto, RouterLink, StateMessage],
  providers: [OrderList],
  templateUrl: './orders-page.html',
  styleUrl: './orders-page.css',
})
export class OrdersPage {
  private readonly router = inject(Router);
  private readonly params = toSignal(inject(ActivatedRoute).queryParamMap, {
    requireSync: true,
  });
  protected readonly list = inject(OrderList);
  protected readonly products = inject(Products);
  protected readonly store = inject(Store);
  protected readonly permissions = inject(Permissions);

  /** La orden de la dirección; sin ella se muestra la primera de la lista. */
  readonly id = input<string>();

  protected readonly seesAll = this.permissions.can('orders:read');
  protected readonly heading = this.seesAll ? 'Órdenes' : 'Mis órdenes';
  protected readonly view = statusView;
  protected readonly number = shortNumber;
  protected readonly note = noteOf;
  protected readonly statuses = ALL_STATUSES.map((status) => ({ status, ...STATUSES[status] }));

  /** Un estado que no existe se ignora. */
  protected readonly filter = computed<readonly OrderStatus[]>(
    () => {
      const wanted = this.params().getAll('estado');
      return ALL_STATUSES.filter((status) => wanted.includes(status));
    },
    { equal: same },
  );
  protected readonly groups = computed(() =>
    [
      { label: 'Todas', statuses: [] },
      { label: 'Activas', statuses: ACTIVE_ORDERS },
      { label: 'Pasadas', statuses: PAST_ORDERS },
    ].map((group) => ({
      ...group,
      on: same([...group.statuses].sort(), [...this.filter()].sort()),
    })),
  );
  protected readonly selected = computed(() => this.id() ?? this.list.first());
  /** En una lista de una sola orden: así, al elegir otra, el detalle se crea de nuevo. */
  protected readonly shown = computed(() => {
    const id = this.selected();
    return id === null ? [] : [id];
  });
  protected readonly known = computed(() =>
    this.list.orders()?.find(({ order_id }) => order_id === this.selected()),
  );

  constructor() {
    this.products.load();
    effect(() => {
      const statuses = this.filter();
      untracked(() => {
        this.list.filter(statuses);
      });
    });
  }

  protected toggle(status: OrderStatus): void {
    const filter = this.filter();
    this.show(
      filter.includes(status) ? filter.filter((other) => other !== status) : [...filter, status],
    );
  }

  protected show(statuses: readonly OrderStatus[]): void {
    void this.router.navigate(['/ordenes'], { queryParams: { estado: statuses } });
  }

  /** "Botas de trekking y 2 más". */
  protected title({ lines: [first, ...others] }: OrderOut): string {
    const name = this.products.name(first?.sku ?? '');
    return others.length === 0 ? name : `${name} y ${String(others.length)} más`;
  }
}

function same(one: readonly string[], other: readonly string[]): boolean {
  return one.join() === other.join();
}
