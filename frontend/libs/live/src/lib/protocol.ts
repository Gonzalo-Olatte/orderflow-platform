// Mensajes de `/ws`, como los define docs/live-protocol.md. No están en el OpenAPI de audit-catalog,
// así que estos tipos no se generan.

/**
 * Un evento de dominio, con los campos de la línea de tiempo salvo `recorded_at`. En los eventos de
 * stock, `payload` no trae `source_order_id`.
 */
export interface LiveEvent {
  readonly event_id: string;
  readonly event_type: string;
  readonly event_version: number;
  /** La orden, o el SKU en los eventos de producto. */
  readonly aggregate_id: string;
  /** Orden de publicación: los eventos de una orden se ordenan por este número. */
  readonly position: number | null;
  readonly occurred_at: string;
  readonly correlation_id: string | null;
  readonly payload: Readonly<Record<string, unknown>>;
}

export interface EventMessage {
  readonly type: 'event';
  readonly channel: 'order' | 'stock';
  readonly order_id: string | null;
  readonly event: LiveEvent;
}

interface CartMessage {
  readonly sku: string;
  readonly event_id: string;
  readonly position: number | null;
  readonly occurred_at: string;
}

export interface PriceChanged extends CartMessage {
  readonly type: 'price_changed';
  readonly old_price: string;
  readonly old_currency: string;
  readonly new_price: string;
  readonly new_currency: string;
}

export interface StockChanged extends CartMessage {
  readonly type: 'stock_changed';
  /** Unidades disponibles para nuevas órdenes. */
  readonly available: number;
}

export type LiveErrorCode =
  | 'invalid_message'
  | 'message_too_large'
  | 'order_not_found'
  | 'store_unavailable'
  | 'too_many_subscriptions'
  | 'resume_not_allowed';

export type Subscription =
  | { readonly channel: 'order'; readonly order_id: string }
  | { readonly channel: 'stock' }
  | { readonly channel: 'cart'; readonly skus: readonly string[] };

export type Channel = Subscription['channel'];

/** El último aviso recibido y por qué canal llegó: desde ahí se reanuda. */
export interface Cursor {
  readonly event_id: string;
  readonly channel: Channel;
}

export type ClientMessage =
  | ({ readonly type: 'subscribe'; readonly id: string } & Subscription)
  | { readonly type: 'unsubscribe'; readonly channel: Channel; readonly order_id?: string }
  | ({
      readonly type: 'resume';
      readonly id: string;
      readonly subscriptions: readonly Subscription[];
    } & Cursor)
  | { readonly type: 'ack'; readonly event_id: string }
  | { readonly type: 'ping' };

export interface Resumed {
  readonly type: 'resumed';
  readonly id: string;
  /** `false`: el servidor no sabe qué se perdió y hay que volver a leer por REST. */
  readonly complete: boolean;
  /** Solo pueden fallar las órdenes. */
  readonly failed: readonly { readonly order_id: string; readonly code: LiveErrorCode }[];
}

export type ServerMessage =
  | EventMessage
  | PriceChanged
  | StockChanged
  | Resumed
  | { readonly type: 'subscribed'; readonly id: string }
  | { readonly type: 'unsubscribed' }
  | { readonly type: 'pong' }
  | { readonly type: 'error'; readonly id: string | null; readonly code: LiveErrorCode };

/**
 * Hay que leer el dato por REST: la suscripción recién quedó activa, o se perdieron cambios que el
 * servidor no puede reenviar. Llega ya suscrito, así que nada se pierde mientras se lee.
 */
export interface Reload {
  readonly type: 'reload';
}

/**
 * El servidor rechazó lo pedido y no se reintenta: para volver a probar, hay que suscribirse de nuevo.
 * En el carrito pueden seguir llegando avisos de la lista anterior. Puede llegar `reload` después, si
 * la conexión se corta y vuelve o si otra vista de lo mismo prueba con éxito.
 */
export interface Unavailable {
  readonly type: 'unavailable';
  readonly code: LiveErrorCode;
}

/** Lo que recibe quien sigue una orden, o el stock y los precios de todos los productos. */
export type EventUpdate = EventMessage | Reload | Unavailable;

/** Lo que recibe quien sigue los productos de un carrito. */
export type CartUpdate = PriceChanged | StockChanged | Reload | Unavailable;
