import { inject, Injectable, signal } from '@angular/core';
import { firstValueFrom, timer } from 'rxjs';
import { ApiError, generalMessage } from './api-error';
import type { OrderIn, OrderOut } from './generated/orders/models';
import { OrdersClient } from './generated/orders/services';
import { newIdempotencyKey } from './idempotency-key';

/** Cuántas veces se envía una compra antes de dejar de esperar: la primera y tres repeticiones. */
export const MAX_ATTEMPTS = 4;
/** Lo máximo que se espera entre dos envíos, aunque el servidor pida más. */
const MAX_WAIT_SECONDS = 10;
/** Mensaje mientras no se conoce el resultado y ya no se repite más. */
export const PURCHASE_UNANSWERED = 'Tu compra se está procesando, revisa tus órdenes';
const STORAGE_KEY = 'orderflow.purchases';
const KEYS_STORAGE_KEY = 'orderflow.order-keys';
/** De cuántas órdenes se recuerda la clave: las últimas creadas en este navegador. */
const REMEMBERED_KEYS = 100;

/** Lo que se compra: un carrito, o las líneas de una orden nueva. */
export type PurchaseRequest = { readonly cart_id: string } | OrderIn;

export type PurchaseResult =
  | { readonly status: 'created'; readonly order: OrderOut }
  /** El servidor la rechazó y no creó una orden, salvo `IdempotencyKeyReusedError`: ya había una con esa clave. */
  | { readonly status: 'rejected'; readonly error: ApiError }
  /** Se agotaron los envíos. La compra queda abierta: `send` la repite con la misma clave. */
  | { readonly status: 'unknown' };

interface Purchase {
  /** Repetir la compra con la misma clave no crea otra orden. */
  readonly key: string;
  readonly request: PurchaseRequest;
}

/** Una compra enviada cuyo resultado todavía no se conoce. */
export interface OpenPurchase extends Purchase {
  /** Los envíos en curso; `null` si se agotaron o si se recargó la página. */
  readonly reply: Promise<PurchaseResult> | null;
}

/**
 * Envía las compras: una sola clave por intención de compra, y la repetición silenciosa mientras no se
 * conozca el resultado (docs/ui-spec.md §7.1). Vive más que la vista, y las compras abiertas se guardan
 * en la pestaña: salir de la vista o recargar no pierde la clave.
 */
@Injectable({ providedIn: 'root' })
export class Purchases {
  private readonly orders = inject(OrdersClient);
  private readonly pending = signal<ReadonlyMap<string, OpenPurchase>>(saved());

  /** Con qué clave se creó la orden, o `undefined` si no se creó en este navegador: la API no la entrega. */
  keyOf(orderId: string): string | undefined {
    return rememberedKeys().get(orderId);
  }

  /**
   * La compra abierta de ese carrito. Para una orden nueva, la única que puede haber, aunque sus líneas
   * sean otras.
   */
  open(request: PurchaseRequest): OpenPurchase | undefined {
    return this.pending().get(slot(request));
  }

  /**
   * Compra. Si ya hay una compra abierta no crea otra: espera la que está en curso, o repite la que quedó
   * sin resultado, con sus datos y su clave.
   */
  send(request: PurchaseRequest): Promise<PurchaseResult> {
    const id = slot(request);
    const open = this.pending().get(id);
    if (open?.reply) return open.reply;
    // Es una copia: lo que cambie después en la pantalla no cambia lo que se repite.
    const purchase = open ?? { key: newIdempotencyKey(), request: structuredClone(request) };
    const reply = this.complete(id, purchase, open !== undefined);
    this.track(id, { ...purchase, reply });
    return reply;
  }

  private async complete(id: string, purchase: Purchase, sent: boolean): Promise<PurchaseResult> {
    for (let attempt = 1; ; attempt++) {
      try {
        const order = await firstValueFrom(this.request(purchase));
        this.track(id, null);
        remember(order.order_id, purchase.key);
        return { status: 'created', order };
      } catch (reason) {
        const error = reason as ApiError;
        if (isRejection(error, sent)) {
          this.track(id, null);
          // Estos dos no son del cliente: la clave la genera el panel.
          if (error.code?.includes('IdempotencyKey')) console.error(error);
          return { status: 'rejected', error };
        }
        if (attempt === MAX_ATTEMPTS) {
          this.track(id, { ...purchase, reply: null });
          return { status: 'unknown' };
        }
        sent = true;
        await firstValueFrom(timer(waitMs(error, attempt)));
      }
    }
  }

  private request({ key, request }: Purchase) {
    return 'cart_id' in request
      ? this.orders.checkout({ cart_id: request.cart_id, 'Idempotency-Key': key })
      : this.orders.createOrder({ 'Idempotency-Key': key, body: request });
  }

  private track(id: string, purchase: OpenPurchase | null): void {
    const next = new Map(this.pending());
    if (purchase === null) next.delete(id);
    else next.set(id, purchase);
    this.pending.set(next);
    try {
      const open = [...next].map(([slot, { key, request }]) => [slot, { key, request }]);
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(open));
    } catch {
      // Sin almacenamiento, la compra abierta dura hasta recargar.
    }
  }
}

/** Mensaje para el cliente de una compra rechazada (docs/ui-spec.md §8). */
export function purchaseMessage(error: ApiError): string {
  switch (error.code) {
    case 'InvalidIdempotencyKeyError':
      return 'No pudimos enviar la orden';
    case 'IdempotencyKeyReusedError':
      return 'Ya se creó una orden con este envío; revisa tus órdenes antes de crear otra';
    case 'CartPriceChangedError':
      return 'Algunos precios cambiaron. Revísalos antes de comprar';
    case 'CartExpiredError':
      return 'Tu carrito venció por inactividad';
    case 'CartNotFoundError':
      return 'No encontramos el carrito';
    case 'InvalidCartError':
      return 'Tu carrito está vacío';
    case 'InvalidCartStateError':
      return 'Este carrito ya se compró';
    case 'ProductNotFoundError':
      return 'No encontramos el producto';
    case 'InvalidRequestError':
      return generalMessage(error);
  }
  const explained = error.code === 'InsufficientStockError' || error.status === 422;
  return (explained ? error.detail : null) ?? generalMessage(error);
}

/** Rechazos que la API decide con la clave en la mano o que darían lo mismo en cualquier envío. */
const FINAL = new Set([
  'InvalidIdempotencyKeyError',
  'InsufficientStockError',
  'ProductNotFoundError',
  'CartNotFoundError',
  'CartExpiredError',
  'CartPriceChangedError',
  'InvalidCartStateError',
]);

/**
 * Si la respuesta asegura que esta compra no creó una orden.
 *
 * En el primer envío lo asegura todo 4xx, salvo el que avisa que la compra sigue en curso, y la tienda sin
 * configurar. Al repetirlo solo lo aseguran los rechazos propios de la compra: un 403 o un 429, por
 * ejemplo, no dicen qué pasó con el envío anterior.
 */
function isRejection({ code, status }: ApiError, sent: boolean): boolean {
  if (code === 'IdempotencyKeyInProgressError') return false;
  if (code !== null && (FINAL.has(code) || status === 422)) return true;
  return !sent && (code === 'ServiceUnavailable' || (status >= 400 && status < 500));
}

/** Lo que pide el servidor si la compra sigue en curso; si no, 1, 2 y 4 segundos. */
function waitMs({ code, retryAfter }: ApiError, attempt: number): number {
  const asked = code === 'IdempotencyKeyInProgressError' ? retryAfter : null;
  return 1000 * Math.min(asked ?? 2 ** (attempt - 1), MAX_WAIT_SECONDS);
}

function slot(request: PurchaseRequest): string {
  return 'cart_id' in request ? `cart/${request.cart_id}` : 'order';
}

function remember(orderId: string, key: string): void {
  const others = [...rememberedKeys()].filter(([id]) => id !== orderId);
  const keys = [[orderId, key], ...others].slice(0, REMEMBERED_KEYS);
  try {
    localStorage.setItem(KEYS_STORAGE_KEY, JSON.stringify(keys));
  } catch {
    // Sin almacenamiento, el detalle de la orden no muestra su clave.
  }
}

/** La clave de cada orden, de la más nueva a la más antigua; ninguna si no se pueden leer. */
function rememberedKeys(): ReadonlyMap<string, string> {
  try {
    return new Map(
      JSON.parse(localStorage.getItem(KEYS_STORAGE_KEY) ?? '[]') as [string, string][],
    );
  } catch {
    return new Map();
  }
}

/** Las compras que quedaron abiertas al recargar; ninguna si no se pueden leer. */
function saved(): ReadonlyMap<string, OpenPurchase> {
  try {
    const open = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? '[]') as [string, Purchase][];
    return new Map(open.map(([id, { key, request }]) => [id, { key, request, reply: null }]));
  } catch {
    return new Map();
  }
}
