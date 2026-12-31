import { computed, effect, inject, Injectable, signal, untracked } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { filter, firstValueFrom, fromEvent, Observable } from 'rxjs';
import { ApiError, generalMessage } from './api-error';
import type { CartItemOut, CartOut, PriceChangeOut } from './generated/orders/models';
import { OrdersClient } from './generated/orders/services';
import { OpenPurchase, Purchases } from './purchases';

const STORAGE_KEY = 'orderflow.cart';

/** Lo que se agrega: el 410 de un carrito vencido no trae sus productos, así que se recuerdan. */
interface SavedItem {
  readonly sku: string;
  readonly quantity: number;
}

interface SavedCart {
  readonly cart_id: string;
  /** Con el precio que vio el cliente: así las otras pestañas también se enteran de que lo aceptó. */
  readonly items: readonly (SavedItem & { readonly unit_price?: string })[];
}

/**
 * `renewed`: el carrito había vencido y se armó otro, con lo que tenía y lo agregado. `locked`: hay una
 * compra de este carrito sin resultado y no se agregó nada. `unknown`: se envió y no se sabe si se agregó;
 * repetirlo podría sumar dos veces.
 */
export type AddResult = 'added' | 'renewed' | 'locked' | 'unknown';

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
  private readonly changes = signal(0);
  /** El último carrito comprado desde esta pestaña: el cliente ya vio el resultado. */
  private settled: string | undefined;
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
  /** Hay cambios sin terminar, también los pedidos desde otra vista. Comprar ahora compraría otra cosa. */
  readonly changing = computed(() => this.changes() > 0);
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
    let buying: { id: string | undefined; open: OpenPurchase } | null = null;
    effect(() => {
      const open = this.purchase();
      if (buying !== null && open === undefined) {
        const { id, open: finished } = buying;
        void finished.reply?.then(({ status }) => {
          if (status === 'created') this.settled = id;
        });
        untracked(() => void this.load());
      }
      buying = open === undefined ? null : { id: this.id(), open };
    });
    // Otra pestaña cambió el carrito, lo compró (queda sin guardar) o empezó uno nuevo.
    fromEvent<StorageEvent>(window, 'storage')
      .pipe(
        filter(({ key }) => key === STORAGE_KEY),
        takeUntilDestroyed(),
      )
      .subscribe(() => {
        const other = stored();
        if (other !== null) {
          // Ya no hay un vencido que rearmar: hay que leer el que empezó la otra.
          if (other.cart_id !== this.saved()?.cart_id) this.lost.set(null);
          this.saved.set(other);
        }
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
    return this.changeInTurn(() => this.place(sku, quantity));
  }

  setQuantity(sku: string, quantity: number): Promise<void> {
    return this.edit(
      (cart_id) => this.orders.changeQuantity({ cart_id, sku, body: { quantity } }),
      () => this.quantityOf(sku) === quantity,
    );
  }

  remove(sku: string): Promise<void> {
    return this.edit(
      (cart_id) => this.orders.removeItem({ cart_id, sku }),
      () => this.quantityOf(sku) === 0,
    );
  }

  /** `price` es el que muestra el aviso: la API lo rechaza si ya no es el vigente. */
  acceptPrice(sku: string, price: string): Promise<void> {
    return this.edit(
      (cart_id) => this.orders.acceptPrice({ cart_id, sku, body: { price } }),
      () =>
        this.cart()?.items.some(
          (item) => item.sku === sku && Number(item.unit_price) === Number(price),
        ) === true,
    );
  }

  /** Arma un carrito nuevo, con los precios vigentes, con lo que tenía el vencido. */
  renew(): Promise<void> {
    return this.changeInTurn(async () => {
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

  /**
   * Deja de mostrar un carrito comprado si el cliente ya lo sabe: porque lo vio (`seen`) o porque la
   * compra terminó en esta pestaña. Con la compra en camino se conserva.
   */
  dismissBought(seen: boolean): void {
    if (!this.bought() || this.purchase()?.reply) return;
    if (seen || this.id() === this.settled) this.current.set(null);
  }

  private async place(sku: string, quantity: number): Promise<AddResult> {
    // Sin saber qué tiene el carrito guardado, armar otro lo perdería. Se repite si otra pestaña lo reemplazó
    // mientras se leía.
    while (this.unread()) {
      const unreadable = await this.read();
      if (unreadable !== null) throw unreadable;
    }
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
        // Sin respuesta, el servidor puede estar aplicándolo todavía aunque la relectura no lo muestre.
        // Un 502 o un 504 los responde un intermediario, que tampoco sabe si se aplicó.
        const unsure =
          [0, 502, 504].includes(failure.status) ||
          (failure.status >= 500 && this.failure() !== null);
        if (unsure) return 'unknown';
        throw failure;
      }
    }
    const lost = this.lost() ?? [];
    const same = lost.find((item) => item.sku === sku)?.quantity ?? 0;
    const others = lost.filter((item) => item.sku !== sku);
    const built = await this.build([...others, { sku, quantity: same + quantity }]);
    if (!built) return this.place(sku, quantity);
    return lost.length > 0 ? 'renewed' : 'added';
  }

  /**
   * Un cambio del carrito abierto. Falla solo si el carrito sigue sirviendo y el cambio no se aplicó:
   * `applied` lo comprueba en el carrito releído, porque pudo perderse solo la respuesta.
   */
  private edit(
    request: (cartId: string) => Observable<CartOut>,
    applied: () => boolean,
  ): Promise<void> {
    return this.changeInTurn(async () => {
      const cart = this.cart();
      if (cart === null || this.bought()) return;
      const failure = await this.change(request(cart.cart_id));
      if (failure !== null && !this.closed() && !applied()) throw failure;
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
    // Otra pestaña empezó otro carrito mientras se leía este: el aviso ya pidió leer el nuevo.
    const replaced = () => this.saved()?.cart_id !== saved.cart_id;
    try {
      const cart = await firstValueFrom(this.orders.getCart({ cart_id: saved.cart_id }));
      if (!replaced()) this.keep(cart);
    } catch (reason) {
      const error = reason as ApiError;
      if (replaced()) return null;
      if (error.code === 'CartExpiredError' && saved.items.length > 0) {
        this.show(null);
        this.lost.set(saved.items);
      } else if (error.code !== null && [404, 410, 422].includes(error.status)) {
        // Lo dice la API, y no un intermediario mientras ella no está: no existe, venció vacío o lo guardado
        // no es un carrito. No hay nada que recuperar.
        this.show(null);
        this.save(null);
      } else {
        this.currentFailure.set(generalMessage(error));
        return error;
      }
    }
    return null;
  }

  /**
   * Reemplaza el carrito solo cuando el nuevo está completo: si falla, se puede repetir desde cero. Si otra
   * pestaña armó uno mientras tanto, se queda con ese y entrega `false`.
   */
  private async build(items: readonly SavedItem[]): Promise<boolean> {
    const before = this.saved()?.cart_id;
    let cart = await firstValueFrom(this.orders.createCart());
    for (const { sku, quantity } of items) {
      const request = this.orders.addItem({ cart_id: cart.cart_id, body: { sku, quantity } });
      cart = await firstValueFrom(request);
    }
    const other = stored();
    if (other !== null && other.cart_id !== before) {
      this.saved.set(other);
      const unreadable = await this.read();
      if (unreadable !== null) throw unreadable;
      return false;
    }
    this.keep(cart);
    return true;
  }

  private keep(cart: CartOut): void {
    this.show(cart);
    const items = cart.items.map(({ sku, quantity, unit_price }) => ({
      sku,
      quantity,
      unit_price,
    }));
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

  private async changeInTurn<Result>(step: () => Promise<Result>): Promise<Result> {
    this.changes.update((changes) => changes + 1);
    try {
      return await this.inTurn(step);
    } finally {
      this.changes.update((changes) => changes - 1);
    }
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
