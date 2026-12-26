import { HttpClient } from '@angular/common/http';
import { inject, Injectable, signal } from '@angular/core';
import { catchError, firstValueFrom, of } from 'rxjs';

const ORDERS_KEY = 'orderflow.orders';

export interface KnownOrder {
  readonly id: string;
  /** La Idempotency-Key con que se creó. */
  readonly key: string;
  readonly createdAt: string;
}

/**
 * Provisorio: las órdenes creadas en este navegador más las de muestra. La API todavía no las lista;
 * la 4.3.2 agrega `GET /orders` y reemplaza este servicio.
 */
@Injectable({ providedIn: 'root' })
export class KnownOrders {
  private readonly http = inject(HttpClient);
  readonly list = signal<readonly KnownOrder[]>(own());

  async load(): Promise<readonly KnownOrder[]> {
    const samples = await firstValueFrom(
      this.http
        .get<KnownOrder[]>('/ordenes-de-muestra.json')
        .pipe(catchError(() => of<KnownOrder[]>([]))),
    );
    const mine = own();
    const all = [...mine, ...samples.filter((sample) => !mine.some(({ id }) => id === sample.id))];
    this.list.set(all.sort((one, other) => other.createdAt.localeCompare(one.createdAt)));
    return this.list();
  }

  add(id: string, key: string): void {
    const order = { id, key, createdAt: new Date().toISOString() };
    localStorage.setItem(ORDERS_KEY, JSON.stringify([order, ...own()]));
    this.list.update((orders) => [order, ...orders]);
  }
}

function own(): KnownOrder[] {
  return JSON.parse(localStorage.getItem(ORDERS_KEY) ?? '[]') as KnownOrder[];
}
