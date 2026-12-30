import { Component, inject, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import {
  ApiError,
  generalMessage,
  orderNumber,
  OrderOut,
  OrdersClient,
  Permissions,
  Products,
  Store,
} from '@orderflow/api';
import { Badge, statusView } from '@orderflow/ui';

/** Cuántas órdenes recientes se ofrecen. */
const RECENT = 8;

/** Elige la orden que se quiere auditar: por su número, o entre las más recientes. */
@Component({
  selector: 'of-order-search',
  imports: [Badge, RouterLink],
  templateUrl: './order-search.html',
  styleUrl: './order-search.css',
})
export class OrderSearch {
  private readonly orders = inject(OrdersClient);
  private readonly router = inject(Router);
  private readonly permissions = inject(Permissions);
  protected readonly products = inject(Products);
  protected readonly store = inject(Store);

  protected readonly view = statusView;
  protected readonly seesOrders =
    this.permissions.can('orders:read') || this.permissions.can('orders:read_own');
  /** `null` hasta leerlas. */
  protected readonly recent = signal<readonly OrderOut[] | null>(null);
  protected readonly failure = signal<string | null>(null);
  protected readonly invalid = signal(false);

  constructor() {
    if (!this.seesOrders) return;
    this.load();
  }

  protected load(): void {
    this.failure.set(null);
    this.products.load();
    this.orders.listOrders({ limit: RECENT }).subscribe({
      next: ({ orders }) => {
        this.recent.set(orders);
      },
      error: (error: ApiError) => {
        this.failure.set(generalMessage(error));
      },
    });
  }

  protected search(event: Event, text: string): void {
    event.preventDefault();
    const number = orderNumber(text);
    this.invalid.set(number === null);
    if (number !== null) void this.router.navigate(['/ordenes', number, 'auditoria']);
  }
}
