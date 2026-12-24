import {
  CartUpdate,
  ClientMessage,
  Cursor,
  EventMessage,
  EventUpdate,
  LiveErrorCode,
  PriceChanged,
  Resumed,
  StockChanged,
  Subscription,
} from './protocol';

const MAX_RESUME_SUBSCRIPTIONS = 50;
/** Una orden recién creada puede tardar unos segundos en llegar a la auditoría. */
const ORDER_NOT_FOUND_RETRIES_MS = [1_000, 2_000, 4_000];
const STORE_RETRY_MAX_MS = 30_000;

/** Una vista que sigue una orden, el stock o los productos de un carrito. */
export interface Watcher {
  readonly channel: Subscription['channel'];
  /** Solo en `order`. */
  readonly orderId?: string;
  /** Los productos del carrito; vacío en los demás canales. */
  skus: ReadonlySet<string>;
  readonly emit: (update: EventUpdate | CartUpdate) => void;
}

interface Retry {
  /** Fallas seguidas con el mismo `code`. */
  readonly failures: number;
  readonly code: LiveErrorCode;
  /** No se vuelve a pedir hasta que pase la espera o, si no la hay, hasta que una vista lo pida. */
  readonly blocked: boolean;
  readonly timer?: ReturnType<typeof setTimeout>;
}

/**
 * Mantiene en el servidor las suscripciones que piden las vistas. Varias vistas pueden seguir lo
 * mismo: el servidor recibe una sola suscripción, con la unión de los SKU en el carrito.
 *
 * `requested` es lo que el servidor tendrá cuando procese todo lo enviado y `active`, lo que ya
 * confirmó. Si `requested` ya no conserva el objeto que se envió, la respuesta es de un carrito que
 * cambió antes de que llegara.
 */
export class Subscriptions {
  private readonly watchers = new Set<Watcher>();
  /** Vistas cuyo dato puede estar atrasado: al activarse su suscripción deben leer por REST. */
  private readonly stale = new Set<Watcher>();
  private readonly requested = new Map<string, Subscription>();
  private readonly active = new Map<string, Subscription>();
  /** Lo enviado que espera respuesta, por el `id` del mensaje. */
  private readonly pending = new Map<string, Map<string, Subscription>>();
  private readonly retries = new Map<string, Retry>();
  private send: ((message: ClientMessage) => void) | null = null;
  private resumeId: string | null = null;
  private lastId = 0;

  watch(watcher: Watcher): void {
    this.watchers.add(watcher);
    this.changed(watcher);
  }

  setSkus(watcher: Watcher, skus: ReadonlySet<string>): void {
    watcher.skus = skus;
    this.changed(watcher);
  }

  unwatch(watcher: Watcher): void {
    this.watchers.delete(watcher);
    this.stale.delete(watcher);
    this.sync();
  }

  /** Conexión nueva: reanuda con un solo `resume` o, si no hay desde dónde, se suscribe a todo. */
  open(send: (message: ClientMessage) => void, cursor: Cursor | null): void {
    this.send = send;
    const wanted = this.wanted();
    if (cursor === null || wanted.size === 0 || wanted.size > MAX_RESUME_SUBSCRIPTIONS) {
      this.markStale();
      this.sync();
      return;
    }
    this.resumeId = this.track(wanted);
    send({
      type: 'resume',
      id: this.resumeId,
      ...cursor,
      subscriptions: [...wanted.values()],
    });
  }

  close(): void {
    this.send = null;
    this.requested.clear();
    this.active.clear();
    this.pending.clear();
    for (const [key, retry] of this.retries) {
      // Un pedido inválido lo seguirá siendo y haría rechazar el `resume` completo.
      if (retry.code !== 'invalid_message') this.forgetRetry(key);
    }
  }

  /** Todas las vistas volverán a leer por REST cuando su suscripción esté activa. */
  markStale(): void {
    for (const watcher of this.watchers) this.stale.add(watcher);
  }

  subscribed(id: string): void {
    for (const [key, subscription] of this.answered(id)) this.confirm(key, subscription);
  }

  resumed({ id, complete, failed }: Resumed): void {
    if (!complete) this.markStale();
    const failures = new Map(failed.map((order) => [orderKey(order.order_id), order.code]));
    for (const [key, subscription] of this.answered(id)) {
      const code = failures.get(key);
      if (code === undefined) this.confirm(key, subscription);
      else this.fail(key, code);
    }
  }

  error(id: string, code: LiveErrorCode): void {
    if (id === this.resumeId) {
      // Un `resume` rechazado no suscribe nada: se pide de nuevo, de a uno, lo que no cambió después.
      for (const [key, subscription] of this.answered(id)) {
        if (this.requested.get(key) === subscription) this.requested.delete(key);
      }
      this.markStale();
      this.sync();
      return;
    }
    for (const [key, subscription] of this.answered(id)) {
      if (this.requested.get(key) === subscription) this.fail(key, code);
    }
  }

  deliver(notice: EventMessage | PriceChanged | StockChanged): void {
    if (notice.type !== 'event') {
      this.emit('cart', notice, (watcher) => watcher.skus.has(notice.sku));
    } else {
      this.emit(notice.order_id === null ? 'stock' : orderKey(notice.order_id), notice);
    }
  }

  private changed(watcher: Watcher): void {
    if (!this.covers(watcher)) this.stale.add(watcher);
    // Una vista nueva, o un carrito distinto, vuelve a probar lo que se había dado por perdido.
    this.forgetRetry(keyOf(watcher));
    this.sync();
  }

  /** Lleva el servidor a lo que piden las vistas, enviando solo lo que cambió. */
  private sync(): void {
    const watched = new Set([...this.watchers].map(keyOf));
    for (const key of this.retries.keys()) {
      if (!watched.has(key)) this.forgetRetry(key);
    }
    if (this.send === null) return;
    const wanted = this.wanted();
    for (const [key, subscription] of this.requested) {
      if (wanted.has(key) || this.retries.get(key)?.blocked) continue;
      this.requested.delete(key);
      this.active.delete(key);
      for (const sent of this.pending.values()) sent.delete(key);
      this.send(
        subscription.channel === 'order'
          ? { type: 'unsubscribe', channel: 'order', order_id: subscription.order_id }
          : { type: 'unsubscribe', channel: subscription.channel },
      );
    }
    for (const [key, subscription] of wanted) {
      const current = this.requested.get(key);
      if (current !== undefined && sameSkus(current, subscription)) continue;
      const id = this.track(new Map([[key, subscription]]));
      this.send({ type: 'subscribe', id, ...subscription });
    }
  }

  /** Una suscripción por cada cosa que siguen las vistas, sin las que esperan un reintento. */
  private wanted(): Map<string, Subscription> {
    const wanted = new Map<string, Subscription>();
    const skus = new Set<string>();
    for (const watcher of this.watchers) {
      const key = keyOf(watcher);
      if (this.retries.get(key)?.blocked) continue;
      if (watcher.orderId !== undefined) {
        wanted.set(key, { channel: 'order', order_id: watcher.orderId });
      } else if (watcher.channel === 'stock') {
        wanted.set(key, { channel: 'stock' });
      } else {
        for (const sku of watcher.skus) skus.add(sku);
      }
    }
    if (skus.size > 0) wanted.set('cart', { channel: 'cart', skus: [...skus].sort() });
    return wanted;
  }

  private track(subscriptions: Map<string, Subscription>): string {
    const id = String(++this.lastId);
    this.pending.set(id, subscriptions);
    for (const [key, subscription] of subscriptions) this.requested.set(key, subscription);
    return id;
  }

  /**
   * Lo que pedía el mensaje `id`, salvo lo que se dejó de seguir: `sync` lo quita, también mientras
   * se recorre, porque una vista puede dejar de seguir algo al atender la misma respuesta.
   */
  private *answered(id: string): Generator<[string, Subscription]> {
    yield* this.pending.get(id) ?? [];
    this.pending.delete(id);
  }

  private confirm(key: string, subscription: Subscription): void {
    this.active.set(key, subscription);
    if (this.requested.get(key) !== subscription) {
      // El carrito cambió después: por un momento el servidor no sigue lo que falta en esta lista.
      for (const watcher of this.watchers) {
        if (keyOf(watcher) === key && !this.covers(watcher)) this.stale.add(watcher);
      }
      return;
    }
    this.forgetRetry(key);
    this.emit(key, { type: 'reload' }, (watcher) => {
      return this.covers(watcher) && this.stale.delete(watcher);
    });
  }

  private fail(key: string, code: LiveErrorCode): void {
    // Si falló un cambio del carrito, el servidor conserva la lista anterior.
    const previous = this.active.get(key);
    if (previous === undefined) this.requested.delete(key);
    else this.requested.set(key, previous);
    for (const watcher of this.watchers) {
      if (keyOf(watcher) === key) this.stale.add(watcher);
    }

    const last = this.retries.get(key);
    const failures = last?.code === code ? last.failures : 0;
    const delay = retryDelay(code, failures);
    if (delay === null) {
      this.retries.set(key, { failures, code, blocked: true });
      this.emit(key, { type: 'unavailable', code });
      return;
    }
    const timer = setTimeout(() => {
      this.retries.set(key, { failures: failures + 1, code, blocked: false });
      this.sync();
    }, delay);
    this.retries.set(key, { failures: failures + 1, code, blocked: true, timer });
  }

  private forgetRetry(key: string): void {
    clearTimeout(this.retries.get(key)?.timer);
    this.retries.delete(key);
  }

  /** Si el servidor ya confirmó todo lo que sigue la vista. */
  private covers(watcher: Watcher): boolean {
    const active = this.active.get(keyOf(watcher));
    if (active?.channel !== 'cart') return active !== undefined;
    return [...watcher.skus].every((sku) => active.skus.includes(sku));
  }

  private emit(
    key: string,
    update: EventUpdate | CartUpdate,
    accepts: (watcher: Watcher) => boolean = () => true,
  ): void {
    // Copia: una vista puede dejar de seguir, o empezar, al recibir el aviso.
    for (const watcher of [...this.watchers]) {
      if (keyOf(watcher) === key && accepts(watcher)) watcher.emit(update);
    }
  }
}

function orderKey(orderId: string): string {
  return `order:${orderId}`;
}

function keyOf(watcher: Watcher): string {
  return watcher.orderId === undefined ? watcher.channel : orderKey(watcher.orderId);
}

function sameSkus(one: Subscription, other: Subscription): boolean {
  const skus = (subscription: Subscription) =>
    subscription.channel === 'cart' ? subscription.skus.join() : '';
  return skus(one) === skus(other);
}

/** Espera antes de volver a pedir, o `null` si repetirlo no serviría. */
function retryDelay(code: LiveErrorCode, failures: number): number | null {
  if (code === 'order_not_found') return ORDER_NOT_FOUND_RETRIES_MS[failures] ?? null;
  if (code === 'store_unavailable') return Math.min(1_000 * 2 ** failures, STORE_RETRY_MAX_MS);
  return null;
}
