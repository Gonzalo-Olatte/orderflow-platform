import { computed, inject, Injectable, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { ApiError } from './api-error';
import type { CartOut } from './generated/orders/models';
import { OrdersClient } from './generated/orders/services';

const CART_KEY = 'orderflow.cart';

/** El carrito activo: lo usan el shell (cantidad), el catálogo (agregar) y la vista del carrito. */
@Injectable({ providedIn: 'root' })
export class CartStore {
  private readonly orders = inject(OrdersClient);

  readonly cart = signal<CartOut | null>(null);
  /** El carrito venció: `cart` conserva lo que tenía, para armar uno nuevo. */
  readonly expired = signal(false);
  readonly count = computed(() =>
    this.expired() ? 0 : (this.cart()?.items ?? []).reduce((sum, item) => sum + item.quantity, 0),
  );

  /** Lee el carrito guardado en este navegador. Uno ya comprado se descarta. */
  async load(): Promise<void> {
    const id = localStorage.getItem(CART_KEY);
    if (id === null) return;
    try {
      const cart = await firstValueFrom(this.orders.getCart({ cart_id: id }));
      if (cart.order_id === null) this.keep(cart);
      else this.clear();
    } catch (error) {
      if (!this.ended(error)) throw error;
    }
  }

  async add(sku: string, quantity = 1): Promise<void> {
    const body = { sku, quantity };
    const current = this.expired() ? null : this.cart();
    if (current) {
      try {
        this.keep(await firstValueFrom(this.orders.addItem({ cart_id: current.cart_id, body })));
        return;
      } catch (error) {
        if (!this.ended(error)) throw error;
      }
    }
    const { cart_id } = await firstValueFrom(this.orders.createCart());
    this.keep(await firstValueFrom(this.orders.addItem({ cart_id, body })));
  }

  async change(sku: string, quantity: number): Promise<void> {
    await this.update((cart_id) =>
      this.orders.changeQuantity({ cart_id, sku, body: { quantity } }),
    );
  }

  async remove(sku: string): Promise<void> {
    await this.update((cart_id) => this.orders.removeItem({ cart_id, sku }));
  }

  async acceptPrice(sku: string): Promise<void> {
    await this.update((cart_id) => this.orders.acceptPrice({ cart_id, sku }));
  }

  /** Arma un carrito nuevo, con los precios actuales, con lo que tenía el vencido. */
  async renew(): Promise<void> {
    const items = this.cart()?.items ?? [];
    this.clear();
    for (const { sku, quantity } of items) await this.add(sku, quantity);
  }

  clear(): void {
    localStorage.removeItem(CART_KEY);
    this.cart.set(null);
    this.expired.set(false);
  }

  private async update(
    request: (cartId: string) => ReturnType<OrdersClient['getCart']>,
  ): Promise<void> {
    const cart = this.cart();
    if (cart === null) return;
    try {
      this.keep(await firstValueFrom(request(cart.cart_id)));
    } catch (error) {
      if (!this.ended(error)) throw error;
    }
  }

  private keep(cart: CartOut): void {
    localStorage.setItem(CART_KEY, cart.cart_id);
    this.cart.set(cart);
    this.expired.set(false);
  }

  /** `true` si el error dice que ese carrito ya no se puede usar. */
  private ended(error: unknown): boolean {
    if (!(error instanceof ApiError)) return false;
    if (error.status === 410 && this.cart() !== null) {
      this.expired.set(true);
      return true;
    }
    if (error.status === 410 || error.status === 404 || error.code === 'InvalidCartStateError') {
      this.clear();
      return true;
    }
    return false;
  }
}
