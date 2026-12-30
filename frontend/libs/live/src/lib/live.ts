import {
  DestroyRef,
  EnvironmentProviders,
  inject,
  Injectable,
  InjectionToken,
  makeEnvironmentProviders,
  signal,
} from '@angular/core';
import { Observable } from 'rxjs';
import { LiveState } from './live-state';
import { CartUpdate, ClientMessage, Cursor, EventUpdate, ServerMessage } from './protocol';
import { Subscriptions, Watcher } from './subscriptions';

const PING_INTERVAL_MS = 15_000;
/** Tiempo máximo para abrir la conexión y para recibir algo después de un `ping`. */
const REPLY_TIMEOUT_MS = 10_000;
/** Espera antes de cada reintento. Agotados, sigue probando con la última. */
const RETRY_DELAYS_MS = [1_000, 2_000, 4_000, 8_000, 16_000];
const LAST_RETRY_DELAY_MS = 30_000;
const RETRIES_BEFORE_OFFLINE = RETRY_DELAYS_MS.length + 1;
/** Cada espera varía hasta ±20 %, para que los paneles no vuelvan todos a la vez. */
const JITTER = 0.2;

const LIVE_URL = new InjectionToken<string>('LIVE_URL');

/** `auditUrl` es la dirección de audit-catalog en `config.json`; la conexión va a su `/ws`. */
export function provideLive(auditUrl: string): EnvironmentProviders {
  return makeEnvironmentProviders([
    { provide: LIVE_URL, useValue: `${auditUrl.replace(/^http/, 'ws')}/ws` },
  ]);
}

/**
 * La conexión en vivo del panel: una por pestaña, compartida por el shell y los remotos. Cumple
 * docs/live-protocol.md y los estados de docs/ui-spec.md §6.
 *
 * Se abre con la primera suscripción, o antes con `start()`, y se mantiene sola: si se corta, vuelve
 * a conectar y reanuda. Las vistas leen su dato por REST y siguen los cambios desde aquí; cuando
 * llega `reload`, vuelven a leer por REST.
 */
@Injectable({ providedIn: 'root' })
export class Live {
  private readonly url = inject(LIVE_URL);
  private readonly subscriptions = new Subscriptions();
  private readonly currentState = signal<LiveState>('reconnecting');
  private readonly lastEvent = signal<string | null>(null);

  private socket: WebSocket | null = null;
  private started = false;
  /** Reintentos desde la última conexión que duró al menos un ping. */
  private retries = 0;
  private cursor: Cursor | null = null;
  private acknowledged: Cursor | null = null;
  private retryTimer?: ReturnType<typeof setTimeout>;
  private replyTimer?: ReturnType<typeof setTimeout>;
  private pingTimer?: ReturnType<typeof setInterval>;

  readonly state = this.currentState.asReadonly();
  /** Hora (UTC, ISO 8601) en que ocurrió el último evento recibido. */
  readonly lastEventAt = this.lastEvent.asReadonly();

  constructor() {
    const listeners = new AbortController();
    const listen = (target: EventTarget, event: string, action: () => void) => {
      target.addEventListener(event, action, { signal: listeners.signal });
    };
    listen(window, 'online', () => {
      this.wake();
    });
    listen(window, 'offline', () => {
      if (this.started) this.lost();
    });
    // El navegador frena los temporizadores de una pestaña oculta: al volver no se los espera.
    listen(document, 'visibilitychange', () => {
      if (!document.hidden) this.wake();
    });
    inject(DestroyRef).onDestroy(() => {
      listeners.abort();
      this.disconnect();
    });
  }

  /** Los eventos de una orden. Pueden repetir los que ya trajo REST: se descartan por `event_id`. */
  order(orderId: string): Observable<EventUpdate> {
    return this.follow({ channel: 'order', orderId: canonicalOrderId(orderId) });
  }

  /** Los cambios de stock y de precio de todos los productos. */
  stock(): Observable<EventUpdate> {
    return this.follow({ channel: 'stock' });
  }

  /**
   * Los cambios de precio y de stock de los productos del carrito. `skus` emite la lista completa
   * cada vez que cambia, o vacía si no queda ninguno: los que siguen no pierden avisos.
   */
  cart(skus: Observable<readonly string[]>): Observable<CartUpdate> {
    return this.follow({ channel: 'cart' }, skus);
  }

  /** Abre la conexión sin esperar a la primera suscripción. */
  start(): void {
    if (this.started) return;
    this.started = true;
    this.connect();
  }

  /** "Reintentar ahora": conecta sin esperar al próximo reintento. */
  retryNow(): void {
    this.start();
    this.wake();
  }

  private follow<Update extends EventUpdate | CartUpdate>(
    target: Pick<Watcher, 'channel' | 'orderId'>,
    skus?: Observable<readonly string[]>,
  ): Observable<Update> {
    return new Observable((subscriber) => {
      const watcher: Watcher = {
        ...target,
        skus: new Set(),
        emit: (update) => {
          subscriber.next(update as Update);
        },
      };
      this.subscriptions.watch(watcher);
      subscriber.add(() => {
        this.subscriptions.unwatch(watcher);
      });
      subscriber.add(
        skus?.subscribe((list) => {
          this.subscriptions.setSkus(watcher, new Set(list.map((sku) => sku.trim().toUpperCase())));
        }),
      );
      this.start();
    });
  }

  private connect(): void {
    clearTimeout(this.retryTimer);
    const socket = new WebSocket(this.url);
    this.socket = socket;
    this.expectReply();
    socket.onopen = () => {
      this.stopWaiting();
      this.subscriptions.open((message) => {
        this.send(message);
      }, this.cursor);
      this.ping();
      this.pingTimer = setInterval(() => {
        // Ya respondió: si no, se habría cortado a los 10 s. Si corta enseguida, la espera sigue creciendo.
        this.retries = 0;
        this.ping();
      }, PING_INTERVAL_MS);
    };
    socket.onmessage = ({ data }: MessageEvent<string>) => {
      this.receive(JSON.parse(data) as ServerMessage);
    };
    socket.onclose = () => {
      this.lost();
    };
  }

  private receive(message: ServerMessage): void {
    this.stopWaiting();
    // Abrir el socket no basta: la conexión cuenta cuando el servidor responde algo.
    if (this.state() !== 'connected') {
      if (this.state() === 'offline') this.subscriptions.markStale();
      this.currentState.set('connected');
    }
    switch (message.type) {
      case 'event':
        this.cursor = { event_id: message.event.event_id, channel: message.channel };
        this.lastEvent.set(message.event.occurred_at);
        this.subscriptions.deliver(message);
        break;
      case 'price_changed':
      case 'stock_changed':
        this.cursor = { event_id: message.event_id, channel: 'cart' };
        this.lastEvent.set(message.occurred_at);
        this.subscriptions.deliver(message);
        break;
      case 'subscribed':
        this.subscriptions.subscribed(message.id);
        break;
      case 'resumed':
        this.subscriptions.resumed(message);
        break;
      case 'error':
        if (message.id !== null) this.subscriptions.error(message.id, message.code);
    }
  }

  private send(message: ClientMessage): void {
    this.socket?.send(JSON.stringify(message));
  }

  /** Señal de vida; de paso confirma el último evento recibido, para los logs del servidor. */
  private ping(): void {
    if (this.cursor !== null && this.cursor !== this.acknowledged) {
      this.send({ type: 'ack', event_id: this.cursor.event_id });
      this.acknowledged = this.cursor;
    }
    this.send({ type: 'ping' });
    this.expectReply();
  }

  /** Cualquier mensaje vale como respuesta. Sin ninguno a tiempo, la conexión se da por caída. */
  private expectReply(): void {
    this.replyTimer ??= setTimeout(() => {
      this.lost();
    }, REPLY_TIMEOUT_MS);
  }

  private stopWaiting(): void {
    clearTimeout(this.replyTimer);
    this.replyTimer = undefined;
  }

  /** Conecta de inmediato o, si ya hay conexión, comprueba que siga viva. */
  private wake(): void {
    if (!this.started) return;
    if (this.socket === null) this.connect();
    else if (this.socket.readyState === WebSocket.OPEN) this.ping();
  }

  /** La conexión se cortó o no se pudo abrir: programa el siguiente intento. */
  private lost(): void {
    this.disconnect();
    const offline =
      this.state() === 'offline' || this.retries >= RETRIES_BEFORE_OFFLINE || !navigator.onLine;
    this.currentState.set(offline ? 'offline' : 'reconnecting');
    const delay = RETRY_DELAYS_MS[this.retries] ?? LAST_RETRY_DELAY_MS;
    this.retries += 1;
    this.retryTimer = setTimeout(
      () => {
        this.connect();
      },
      delay * (1 + JITTER * (2 * Math.random() - 1)),
    );
  }

  private disconnect(): void {
    clearTimeout(this.retryTimer);
    clearInterval(this.pingTimer);
    this.stopWaiting();
    this.subscriptions.close();
    const socket = this.socket;
    this.socket = null;
    if (socket === null) return;
    socket.onopen = socket.onmessage = socket.onclose = null;
    socket.close();
  }
}

/** Como audit-catalog nombra la orden: en minúsculas y con guiones. */
function canonicalOrderId(orderId: string): string {
  return orderId.toLowerCase().replace(/^(\w{8})(\w{4})(\w{4})(\w{4})(\w{12})$/, '$1-$2-$3-$4-$5');
}
