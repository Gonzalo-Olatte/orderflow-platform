import { HttpClient } from '@angular/common/http';
import { Component, inject, InjectionToken, signal } from '@angular/core';
import { CartStore, OrdersClient, Permission, Permissions, Store } from '@orderflow/api';
import { Look, Toasts } from '@orderflow/ui';
import { firstValueFrom } from 'rxjs';
import { Router } from '@angular/router';

/** `review` de config.json: solo lo activa el arranque de la revisión del diseño. */
export const REVIEW = new InjectionToken<boolean>('REVIEW', { factory: () => false });

const BRAND_KEY = 'orderflow.review.brand';
const ROLE_KEY = 'orderflow.review.role';

/** Dos de los siete roles de docs/roles-and-permissions.md, sin los permisos que el panel no usa. */
const ROLES: Readonly<Record<string, readonly Permission[]>> = {
  admin: [
    'orders:read',
    'orders:read_timeline',
    'orders:cancel',
    'orders:dispatch',
    'orders:deliver',
    'orders:fail_delivery',
    'orders:receive_return',
    'catalog:read',
    'stock:read',
    'stock:adjust',
    'store:read',
  ],
  client: [
    'carts:use_own',
    'orders:create_own',
    'orders:read_own',
    'orders:pay_own',
    'orders:cancel_own',
    'orders:retract_own',
    'catalog:read',
    'store:read',
  ],
};

/**
 * Barra para revisar el diseño: cambia la tienda y provoca situaciones reales. No es parte del
 * producto y se retira al aprobar la 4.1.3.
 */
@Component({
  selector: 'of-review-bar',
  template: `
    <b>Solo para revisar</b>
    <label>
      Ver como
      <select #role (change)="useRole(role.value)">
        <option value="admin" [selected]="currentRole === 'admin'">Administrador</option>
        <option value="client" [selected]="currentRole === 'client'">Cliente</option>
      </select>
    </label>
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
  private readonly permissions = inject(Permissions);
  private readonly router = inject(Router);

  protected readonly brands = [
    { id: 'default', name: 'Tienda Andes' },
    { id: 'tienda-bosque', name: 'Tienda Bosque' },
    { id: 'tienda-puerto', name: 'Tienda Puerto' },
  ];
  protected readonly current = ReviewBar.savedBrand();
  protected readonly currentRole = localStorage.getItem(ROLE_KEY) === 'client' ? 'client' : 'admin';
  protected readonly look = inject(Look);
  protected readonly liveOn = signal(true);

  constructor() {
    this.permissions.limitTo(ROLES[this.currentRole] ?? null);
    this.http.get<{ on: boolean }>('/revision/en-vivo').subscribe(({ on }) => {
      this.liveOn.set(on);
    });
  }

  static savedBrand(): string {
    return localStorage.getItem(BRAND_KEY) ?? 'default';
  }

  protected useRole(role: string): void {
    localStorage.setItem(ROLE_KEY, role);
    this.permissions.limitTo(ROLES[role] ?? null);
    void this.router.navigate(['/catalogo']);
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
