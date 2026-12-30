import { computed, effect, inject, Injectable, signal, untracked } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { filter, firstValueFrom, fromEvent, Observable } from 'rxjs';
import { ApiError, generalMessage } from './api-error';
import type { CartItemOut, CartOut, PriceChangeOut } from './generated/orders/models';
import { OrdersClient } from './generated/orders/services';
import { Purchases } from './purchases';

const STORAGE_KEY = 'orderflow.cart';

/** Lo que se agrega: el 410 de un carrito vencido no trae sus productos, así que se recuerdan. */
interface SavedItem {
  readonly sku: string;
  readonly quantity: number;
}

interface SavedCart {
  readonly cart_id: string;
  readonly items: readonly SavedItem[];
}

/**
 * `renewed`: el carrito había vencido y se armó otro, con lo que tenía y lo agregado. `locked`: hay una
 * compra de este carrito sin resultado y no se agregó nada.
 */
export type AddResult = 'added' | 'renewed' | 'locked';

/**
 * El carrito de este navegador: lo comparten la barra superior, el catálogo y la vista del carrito, en
 * todas las pestañas (docs/ui-spec.md §5.2).
 *
 * Las lecturas y los cambios van de a uno: la respuesta de una lectura anterior nunca pisa a un cambio.
 */
@Injectable({ providedIn: 'root' })
export class CartStore {
  private readonly orders = inject(OrdersClient);
  private readonly purchases = inject(Purchases);
  /** El carrito que se puede usar o que venció. Uno comprado ya no se recuerda. */
  private readonly saved = signal<SavedCart | null>(stored());
  private readonly current = signal<{ cart: CartOut; at: number } | null>(null);
  /** Lo que tenía el carrito que venció. */
  private readonly lost = signal<readonly SavedItem[] | null>(null);
  private readonly currentFailure = signal<string | null>(null);
  private last: Promise<unknown> = Promise.resolve();
  private nextLoad: Promise<void> | null = null;

  /** `null` si no hay, si venció o si todavía no se lee. Uno comprado trae su `order_id`. */
  readonly cart = computed(() => this.current()?.cart ?? null);
  /** Cuándo se leyó, en `performance.now()`: desde ahí se cuenta `seconds_left`. */
  readonly readAt = computed(() => this.current()?.at ?? 0);
  /** Venció, y `renew` puede armar otro con los mismos productos. */
  readonly expired = computed(() => this.lost() !== null);
  /** Por qué no se pudo leer: lo que se muestra puede ser antiguo. */
  readonly failure = this.currentFailure.asReadonly();
  /** Hay un carrito guardado que todavía no se pudo leer. */
  readonly unread = computed(
    () => this.saved() !== null && this.cart() === null && !this.expired(),
  );
  readonly bought = computed(() => (this.cart()?.order_id ?? null) !== null);
  readonly units = computed(() =>
    this.bought() ? 0 : (this.cart()?.items ?? []).reduce((sum, { quantity }) => sum + quantity, 0),
  );
  readonly id = computed(() => this.cart()?.cart_id);
  /** La compra de este carrito cuyo resultado no se conoce. Mientras tanto no se edita. */
  readonly purchase = computed(() => {
    const cart_id = this.id();
    return cart_id === undefined ? undefined : this.purchases.open({ cart_id });
  });

  constructor() {
    // Al conocerse el resultado de una compra, el carrito cambió: se compró, o la rechazó un precio o el
    // stock. Vale también si el cliente ya salió de la vista.
    let buying = false;
    effect(() => {
      const open = this.purchase() !== undefined;
      if (buying && !open) untracked(() => void this.load());
      buying = open;
    });
    // Otra pestaña cambió el carrito, lo compró (queda sin guardar) o empezó uno nuevo.
    fromEvent<StorageEvent>(window, 'storage')
      .pipe(
        filter(({ key }) => key === STORAGE_KEY),
        takeUntilDestroyed(),
      )
      .subscribe(() => {
        const other = stored();
        if (other !== null) this.saved.set(other);
        void this.load();
      });
  }

  quantityOf(sku: string): number {
    const items = this.bought() ? [] : (this.cart()?.items ?? []);
    return items.find((item) => item.sku === sku)?.quantity ?? 0;
  }

  /** Lee el carrito guardado, si lo hay. Nunca falla: el problema queda en `failure`. */
  load(): Promise<void> {
    // Varios avisos seguidos se resuelven con una sola lectura, si todavía no empieza.
    this.nextLoad ??= this.inTurn(async () => {
      this.nextLoad = null;
      await this.read();
    });
    return this.nextLoad;
  }

  /** Agrega unidades al precio vigente. Si no hay un carrito que sirva, arma uno. */
  add(sku: string, quantity: number): Promise<AddResult> {
    return this.inTurn(async () => {
      const unreadable = this.unread() ? await this.read() : null;
      // Sin saber qué tiene el carrito guardado, armar otro lo perdería.
      if (unreadable !== null) throw unreadable;
      const cart = this.cart();
      if (cart !== null && !this.bought()) {
        if (this.purchase()) return 'locked';
        const before = this.quantityOf(sku);
        const body = { sku, quantity };
        const failure = await this.change(this.orders.addItem({ cart_id: cart.cart_id, body }));
        if (failure === null) return 'added';
        if (!this.closed()) {
          // Se perdió la respuesta, no el envío: repetirlo sumaría dos veces.
          if (this.quantityOf(sku) === before + quantity) return 'added';
          throw failure;
        }
      }
      const lost = this.lost() ?? [];
      const same = lost.find((item) => item.sku === sku)?.quantity ?? 0;
      const others = lost.filter((item) => item.sku !== sku);
      await this.build([...others, { sku, quantity: same + quantity }]);
      return lost.length > 0 ? 'renewed' : 'added';
    });
  }

  setQuantity(sku: string, quantity: number): Promise<void> {
    return this.edit((cart_id) => this.orders.changeQuantity({ cart_id, sku, body: { quantity } }));
  }

  remove(sku: string): Promise<void> {
    return this.edit((cart_id) => this.orders.removeItem({ cart_id, sku }));
  }

  /** `price` es el que muestra el aviso: la API lo rechaza si ya no es el vigente. */
  acceptPrice(sku: string, price: string): Promise<void> {
    return this.edit((cart_id) => this.orders.acceptPrice({ cart_id, sku, body: { price } }));
  }

  /** Arma un carrito nuevo, con los precios vigentes, con lo que tenía el vencido. */
  renew(): Promise<void> {
    return this.inTurn(async () => {
      const lost = this.lost();
      if (lost !== null) await this.build(lost);
    });
  }

  /** Marca los productos cuyo precio cambió, según el 409 al comprar o al aceptar. */
  markChanges(error: ApiError): void {
    const { changes } = error.body as { changes: readonly PriceChangeOut[] };
    const prices = new Map(changes.map(({ sku, current_price }) => [sku, current_price]));
    this.current.update((current) => {
      if (current === null) return null;
      const items = current.cart.items.map((item) =>
        repriced(item, prices.get(item.sku) ?? item.current_price),
      );
      const price_changes = items.some(({ price_change }) => price_change !== null);
      return { ...current, cart: { ...current.cart, items, price_changes } };
    });
  }

  /** Deja de mostrar un carrito que ya se compró, salvo que la compra siga en camino. */
  dismissBought(): void {
    if (this.bought() && !this.purchase()?.reply) this.current.set(null);
  }

  /** Un cambio del carrito abierto. Falla solo si el carrito sigue sirviendo y no se aplicó. */
  private edit(request: (cartId: string) => Observable<CartOut>): Promise<void> {
    return this.inTurn(async () => {
      const cart = this.cart();
      if (cart === null || this.bought()) return;
      const failure = await this.change(request(cart.cart_id));
      if (failure !== null && !this.closed()) throw failure;
    });
  }

  /**
   * Envía un cambio. Si falla vuelve a leer: el carrito pudo vencer o comprarse, otra pestaña pudo
   * cambiarlo, o el cambio pudo aplicarse sin que llegara la respuesta.
   */
  private async change(request: Observable<CartOut>): Promise<ApiError | null> {
    try {
      this.keep(await firstValueFrom(request));
      return null;
    } catch (reason) {
      const error = reason as ApiError;
      if (error.code === 'CartPriceChangedError') this.markChanges(error);
      await this.read();
      return error;
    }
  }

  /** Lee el carrito guardado. Entrega el error solo si no se pudo saber cómo está. */
  private async read(): Promise<ApiError | null> {
    const saved = this.saved();
    if (saved === null) return null;
    try {
      this.keep(await firstValueFrom(this.orders.getCart({ cart_id: saved.cart_id })));
    } catch (reason) {
      const error = reason as ApiError;
      if (error.code === 'CartExpiredError' && saved.items.length > 0) {
        this.show(null);
        this.lost.set(saved.items);
      } else if ([404, 410, 422].includes(error.status)) {
        // No existe, venció vacío o lo guardado no es un carrito: no hay nada que recuperar.
        this.show(null);
        this.save(null);
      } else {
        this.currentFailure.set(generalMessage(error));
        return error;
      }
    }
    return null;
  }

  /** Reemplaza el carrito solo cuando el nuevo está completo: si falla, se puede repetir desde cero. */
  private async build(items: readonly SavedItem[]): Promise<void> {
    let cart = await firstValueFrom(this.orders.createCart());
    for (const { sku, quantity } of items) {
      const request = this.orders.addItem({ cart_id: cart.cart_id, body: { sku, quantity } });
      cart = await firstValueFrom(request);
    }
    this.keep(cart);
  }

  private keep(cart: CartOut): void {
    this.show(cart);
    const items = cart.items.map(({ sku, quantity }) => ({ sku, quantity }));
    this.save(cart.order_id === null ? { cart_id: cart.cart_id, items } : null);
  }

  private show(cart: CartOut | null): void {
    this.current.set(cart && { cart, at: performance.now() });
    this.lost.set(null);
    this.currentFailure.set(null);
  }

  private save(cart: SavedCart | null): void {
    this.saved.set(cart);
    try {
      if (cart === null) localStorage.removeItem(STORAGE_KEY);
      else localStorage.setItem(STORAGE_KEY, JSON.stringify(cart));
    } catch {
      // Sin almacenamiento, el carrito dura hasta recargar.
    }
  }

  /** El carrito ya no admite cambios: no existe, venció o se compró. */
  private closed(): boolean {
    return this.cart() === null || this.bought();
  }

  private inTurn<Result>(step: () => Promise<Result>): Promise<Result> {
    const result = this.last.then(step);
    this.last = result.catch(() => undefined);
    return result;
  }
}

function repriced(item: CartItemOut, current_price: string): CartItemOut {
  const difference = Number(current_price) - Number(item.unit_price);
  const price_change = difference === 0 ? null : difference > 0 ? 'UP' : 'DOWN';
  return { ...item, current_price, price_change };
}

/** El carrito guardado; ninguno si no se puede leer. */
function stored(): SavedCart | null {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null') as SavedCart | null;
  } catch {
    return null;
  }
}

/** Mensaje para el cliente cuando un cambio del carrito no se pudo hacer (docs/ui-spec.md §8). */
export function cartMessage(error: ApiError): string {
  const explained = error.status === 422 && error.code !== 'InvalidRequestError';
  return (explained ? error.detail : null) ?? generalMessage(error);
}
