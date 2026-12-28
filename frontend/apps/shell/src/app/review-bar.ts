import { HttpClient } from '@angular/common/http';
import { Component, inject, InjectionToken, signal } from '@angular/core';
import { CartStore, OrdersClient, Store } from '@orderflow/api';
import { Look, Toasts } from '@orderflow/ui';
import { firstValueFrom } from 'rxjs';

/** `review` de config.json: solo lo activa el arranque de la revisión del diseño. */
export const REVIEW = new InjectionToken<boolean>('REVIEW', { factory: () => false });

const BRAND_KEY = 'orderflow.review.brand';

/**
 * Barra para revisar el diseño: cambia la tienda y provoca situaciones reales. No es parte del
 * producto y se retira al aprobar la 4.1.3.
 */
@Component({
  selector: 'of-review-bar',
  template: `
    <b>Solo para revisar</b>
    <label>
      Tienda
      <select #tenant (change)="useBrand(tenant.value)">
        @for (option of brands; track option.id) {
          <option [value]="option.id" [selected]="option.id === current">{{ option.name }}</option>
        }
      </select>
    </label>
    <span class="looks" role="group" aria-label="Dirección visual">
      <button
        type="button"
        (click)="look.name.set('unidad')"
        [attr.aria-pressed]="look.name() === 'unidad'"
      >
        A · Cada unidad
      </button>
      <button
        type="button"
        (click)="look.name.set('guia')"
        [attr.aria-pressed]="look.name() === 'guia'"
      >
        B · Guía de despacho
      </button>
    </span>
    <button type="button" (click)="look.dark.set(!look.dark())">
      {{ look.dark() ? 'Ver en claro' : 'Ver en oscuro' }}
    </button>
    <button type="button" (click)="raisePrice()">Subir un precio del carrito</button>
    <button type="button" (click)="toggleLive()">
      {{ liveOn() ? 'Cortar conexión en vivo' : 'Reponer conexión en vivo' }}
    </button>
  `,
  styles: `
    :host {
      position: fixed;
      right: 20px;
      bottom: 16px;
      z-index: 10;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px 10px;
      max-width: calc(100vw - 40px);
      padding: 8px 8px 8px 16px;
      border-radius: 14px;
      background: #17171c;
      color: #ffffff;
      font-size: 13px;
      box-shadow: 0 8px 24px rgb(0 0 0 / 30%);
    }

    button,
    select {
      min-height: 36px;
      padding: 0 12px;
      border: 0;
      border-radius: 9px;
      background: #34343e;
      color: #ffffff;
      font-size: 13px;
      font-weight: 600;
    }

    .looks {
      display: flex;
      gap: 2px;
    }

    [aria-pressed='true'] {
      background: #ffffff;
      color: #17171c;
    }
  `,
})
export class ReviewBar {
  private readonly http = inject(HttpClient);
  private readonly orders = inject(OrdersClient);
  private readonly store = inject(Store);
  private readonly cart = inject(CartStore);
  private readonly toasts = inject(Toasts);

  protected readonly brands = [
    { id: 'default', name: 'Tienda Andes' },
    { id: 'tienda-bosque', name: 'Tienda Bosque' },
    { id: 'tienda-puerto', name: 'Tienda Puerto' },
  ];
  protected readonly current = ReviewBar.savedBrand();
  protected readonly look = inject(Look);
  protected readonly liveOn = signal(true);

  constructor() {
    this.http.get<{ on: boolean }>('/revision/en-vivo').subscribe(({ on }) => {
      this.liveOn.set(on);
    });
  }

  static savedBrand(): string {
    return localStorage.getItem(BRAND_KEY) ?? 'default';
  }

  protected useBrand(id: string): void {
    localStorage.setItem(BRAND_KEY, id);
    void this.store.load(id);
  }

  protected async raisePrice(): Promise<void> {
    const item = this.cart.cart()?.items[0];
    if (item === undefined) {
      this.toasts.show('Agrega primero un producto al carrito');
      return;
    }
    const price = String(Number(item.current_price) + 2000);
    await firstValueFrom(this.orders.changePrice({ sku: item.sku, body: { price } }));
    this.toasts.show(`${item.name} ahora cuesta ${this.store.money(price)}. Mira el carrito`);
  }

  protected toggleLive(): void {
    this.http.post<{ on: boolean }>('/revision/en-vivo', null).subscribe(({ on }) => {
      this.liveOn.set(on);
    });
  }
}
